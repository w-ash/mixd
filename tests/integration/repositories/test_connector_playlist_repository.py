"""Integration tests for ConnectorPlaylistRepository with real database.

Covers the Epic-1 additions: snapshot_id round-trip through upsert_model,
and the items-free summary projection, which is the only whole-connector
listing (browse surfaces need the item count, not the items). Also covers the
targeted find-by-identifier fetch every other caller uses.
"""

from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID, uuid4, uuid7

from attrs import evolve
import pytest

from src.domain.entities import ConnectorPlaylist, ConnectorPlaylistItem
from src.domain.repositories.connector import ConnectorPlaylistRepositoryProtocol
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures.tenants import PREDICATE, TEST_USER_ID, acting_as


async def _sees(
    repo: ConnectorPlaylistRepositoryProtocol, playlist_id: UUID, *, user_id: str
) -> bool:
    """Whether the user's own account has shown them the playlist."""
    labels = await repo.get_labels([playlist_id], user_id=user_id)
    return labels[playlist_id].name is not None


def _cp(
    name: str, identifier: str, *, snapshot_id: str | None = "snap"
) -> ConnectorPlaylist:
    return ConnectorPlaylist(
        connector_name="spotify",
        connector_playlist_identifier=identifier,
        name=name,
        description=None,
        owner="me",
        owner_id="me",
        is_public=True,
        collaborative=False,
        follower_count=None,
        items=[],
        track_count=0,
        snapshot_id=snapshot_id,
        last_updated=datetime.now(UTC),
    )


async def _read_back(repo, identifier: str) -> ConnectorPlaylist | None:
    """Fetch one cached playlist by its external identifier."""
    rows = await repo.find_by_identifiers("spotify", [identifier], user_id=TEST_USER_ID)
    return rows[0] if rows else None


class TestSnapshotIdRoundTrip:
    """snapshot_id persists through upsert and re-emerges on read."""

    async def test_upsert_and_read_back(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        identifier = f"sp_{uid}"
        await repo.upsert_model(
            _cp(f"A {uid}", identifier, snapshot_id="snap-abc"), user_id=TEST_USER_ID
        )
        await db_session.flush()

        back = await _read_back(repo, identifier)
        assert back is not None
        assert back.snapshot_id == "snap-abc"

    async def test_upsert_updates_snapshot_on_change(self, db_session):
        """Second upsert with a new snapshot_id overwrites the first."""
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        identifier = f"sp_{uid}"
        await repo.upsert_model(
            _cp(f"A {uid}", identifier, snapshot_id="snap-v1"), user_id=TEST_USER_ID
        )
        await db_session.flush()

        await repo.upsert_model(
            _cp(f"A {uid}", identifier, snapshot_id="snap-v2"), user_id=TEST_USER_ID
        )
        await db_session.flush()

        back = await _read_back(repo, identifier)
        assert back is not None
        assert back.snapshot_id == "snap-v2"

    async def test_a_version_without_a_snapshot_is_a_miss(self, db_session):
        """Nothing dates its tracks, so the service must answer."""
        repo = get_unit_of_work(db_session).get_connector_playlist_repository()

        await repo.upsert_model(_cp("A", "sp", snapshot_id=None), user_id=TEST_USER_ID)

        assert await _read_back(repo, "sp") is None


class TestConnectorScopedListing:
    """The summary listing returns every cached row for one connector."""

    async def test_returns_all_for_connector(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        await repo.upsert_model(
            _cp(f"Alpha {uid}", f"sp_a_{uid}"), user_id=TEST_USER_ID
        )
        await repo.upsert_model(_cp(f"Beta {uid}", f"sp_b_{uid}"), user_id=TEST_USER_ID)
        await db_session.flush()

        rows = await repo.list_summaries_by_connector("spotify", user_id=TEST_USER_ID)
        identifiers = {r.connector_playlist_identifier for r in rows}

        assert f"sp_a_{uid}" in identifiers
        assert f"sp_b_{uid}" in identifiers

    async def test_excludes_other_connectors(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        # Spotify row
        await repo.upsert_model(_cp(f"Spot {uid}", f"sp_{uid}"), user_id=TEST_USER_ID)
        # Last.fm row with different connector
        await repo.upsert_model(
            ConnectorPlaylist(
                connector_name="lastfm",
                connector_playlist_identifier=f"lf_{uid}",
                name=f"LF {uid}",
                description=None,
                owner=None,
                owner_id=None,
                is_public=True,
                collaborative=False,
                follower_count=None,
                items=[],
                raw_metadata={},
                snapshot_id=None,
                last_updated=datetime.now(UTC),
            ),
            user_id=TEST_USER_ID,
        )
        await db_session.flush()

        spotify_rows = await repo.list_summaries_by_connector(
            "spotify", user_id=TEST_USER_ID
        )
        connectors = {r.connector_name for r in spotify_rows}

        assert connectors == {"spotify"}


def _item(identifier: str, position: int) -> ConnectorPlaylistItem:
    return ConnectorPlaylistItem(
        connector_track_identifier=identifier, position=position
    )


def _with_tracks(name: str, identifier: str, **kwargs) -> ConnectorPlaylist:
    return evolve(_cp(name, identifier, **kwargs), items=[_item("t1", 0)])


class TestReplaceUserListing:
    """A listing has metadata only, and it is one user's view of the cache."""

    async def test_the_same_version_keeps_the_cached_tracks(self, db_session):
        repo = get_unit_of_work(db_session).get_connector_playlist_repository()
        await repo.upsert_model(_with_tracks("Old name", "sp"), user_id=TEST_USER_ID)

        await repo.replace_user_listing(
            "spotify", [_cp("New name", "sp")], user_id=TEST_USER_ID
        )

        db_session.expire_all()
        back = await _read_back(repo, "sp")
        assert (back.name, back.track_ids) == ("New name", ["t1"])

    async def test_a_new_version_makes_the_cached_tracks_out_of_date(self, db_session):
        """Else a change on the service never reaches an apply."""
        repo = get_unit_of_work(db_session).get_connector_playlist_repository()
        for identifier in ("moved", "same"):
            await repo.upsert_model(
                _with_tracks("Mix", identifier), user_id=TEST_USER_ID
            )

        await repo.replace_user_listing(
            "spotify",
            [_cp("Mix", "moved", snapshot_id="snap-2"), _cp("Mix", "same")],
            user_id=TEST_USER_ID,
        )

        db_session.expire_all()
        assert await _read_back(repo, "moved") is None
        assert (await _read_back(repo, "same")).track_ids == ["t1"]

    async def test_a_playlist_known_only_from_a_listing_is_a_miss(self, db_session):
        """An import would else use the empty track list."""
        repo = get_unit_of_work(db_session).get_connector_playlist_repository()

        await repo.replace_user_listing(
            "spotify", [_cp("A", "sp")], user_id=TEST_USER_ID
        )

        assert await _read_back(repo, "sp") is None

    async def test_locks_the_shared_rows_in_one_order(self, db_session):
        """Two users' overlapping listings in service order can deadlock."""
        repo = get_unit_of_work(db_session).get_connector_playlist_repository()

        with patch.object(repo, "bulk_upsert", wraps=repo.bulk_upsert) as write:
            await repo.replace_user_listing(
                "spotify", [_cp("B", "b"), _cp("A", "a")], user_id=TEST_USER_ID
            )

        [rows] = [call.args[0] for call in write.await_args_list]
        assert [r["connector_playlist_identifier"] for r in rows] == ["a", "b"]

    async def test_drops_only_this_connectors_listed_playlists(self, db_session):
        repo = get_unit_of_work(db_session).get_connector_playlist_repository()
        lastfm = evolve(_cp("Last.fm", "lf"), connector_name="lastfm")
        await repo.upsert_model(_cp("By link", "by-link"), user_id=TEST_USER_ID)
        await repo.replace_user_listing("lastfm", [lastfm], user_id=TEST_USER_ID)
        await repo.replace_user_listing(
            "spotify", [_cp("Listed", "listed")], user_id=TEST_USER_ID
        )

        await repo.replace_user_listing("spotify", [], user_id=TEST_USER_ID)

        assert [
            [
                p.name
                for p in await repo.list_summaries_by_connector(c, user_id=TEST_USER_ID)
            ]
            for c in ("spotify", "lastfm")
        ] == [["By link"], ["Last.fm"]]
        assert not await repo.has_user_listing("spotify", user_id=TEST_USER_ID)
        assert await repo.has_user_listing("lastfm", user_id=TEST_USER_ID)

    async def test_a_later_fetch_by_identifier_keeps_the_playlist_listed(
        self, db_session
    ):
        repo = get_unit_of_work(db_session).get_connector_playlist_repository()
        await repo.replace_user_listing(
            "spotify", [_cp("A", "a")], user_id=TEST_USER_ID
        )
        await repo.upsert_model(_cp("A", "a"), user_id=TEST_USER_ID)

        await repo.replace_user_listing("spotify", [], user_id=TEST_USER_ID)

        assert await _read_back(repo, "a") is None


@pytest.mark.owner_role(PREDICATE)
async def test_reads_name_the_user_even_where_no_policy_applies(db_session):
    repo = get_unit_of_work(db_session).get_connector_playlist_repository()
    stored = await repo.upsert_model(_cp("Theirs", "theirs"), user_id="someone-else")
    await repo.replace_user_listing(
        "spotify", [_cp("Theirs", "theirs")], user_id="someone-else"
    )

    mine = {"user_id": TEST_USER_ID}
    assert await repo.list_summaries_by_connector("spotify", **mine) == []
    assert await repo.find_by_identifiers("spotify", ["theirs"], **mine) == []
    assert not await repo.has_user_listing("spotify", **mine)
    assert not await _sees(repo, stored.id, **mine)
    await repo.replace_user_listing("spotify", [], **mine)
    assert await _sees(repo, stored.id, user_id="someone-else")


class TestListSummariesByConnector:
    """Summaries carry an item count instead of the items themselves."""

    async def test_item_count_matches_stored_items(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        identifier = f"sp_sum_{uid}"
        stored = _cp(f"Summary {uid}", identifier, snapshot_id="snap-sum")
        stored = ConnectorPlaylist(
            connector_name=stored.connector_name,
            connector_playlist_identifier=identifier,
            name=stored.name,
            description="a description",
            owner="me",
            owner_id="me",
            is_public=True,
            collaborative=False,
            follower_count=7,
            items=[_item(f"t{i}", i) for i in range(3)],
            cover_url="https://i.example/1.jpg",
            track_count=4,
            raw_metadata={"total_tracks": 4},
            snapshot_id="snap-sum",
            last_updated=stored.last_updated,
        )
        await repo.upsert_model(stored, user_id=TEST_USER_ID)
        await db_session.flush()

        summaries = await repo.list_summaries_by_connector(
            "spotify", user_id=TEST_USER_ID
        )
        back = next(
            (s for s in summaries if s.connector_playlist_identifier == identifier),
            None,
        )

        assert back is not None
        assert back.item_count == 3
        assert back.name == stored.name
        assert back.description == "a description"
        assert back.follower_count == 7
        assert back.snapshot_id == "snap-sum"
        assert (back.cover_url, back.track_count) == ("https://i.example/1.jpg", 4)
        assert back.id is not None

    async def test_empty_items_count_zero(self, db_session):
        """items defaults to [], so the count is 0 rather than NULL."""
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        identifier = f"sp_empty_{uid}"
        await repo.upsert_model(_cp(f"Empty {uid}", identifier), user_id=TEST_USER_ID)
        await db_session.flush()

        summaries = await repo.list_summaries_by_connector(
            "spotify", user_id=TEST_USER_ID
        )
        back = next(
            (s for s in summaries if s.connector_playlist_identifier == identifier),
            None,
        )

        assert back is not None
        assert back.item_count == 0


class TestFindByIdentifiers:
    """Targeted fetch by external identifier, no full-connector scan."""

    async def test_returns_only_requested_subset(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        wanted = f"sp_a_{uid}"
        await repo.upsert_model(_cp(f"Alpha {uid}", wanted), user_id=TEST_USER_ID)
        await repo.upsert_model(_cp(f"Beta {uid}", f"sp_b_{uid}"), user_id=TEST_USER_ID)
        await db_session.flush()

        rows = await repo.find_by_identifiers(
            "spotify", [wanted, f"sp_missing_{uid}"], user_id=TEST_USER_ID
        )

        assert [r.connector_playlist_identifier for r in rows] == [wanted]

    async def test_empty_identifiers_short_circuits(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        assert await repo.find_by_identifiers("spotify", [], user_id=TEST_USER_ID) == []

    async def test_excludes_other_connectors(self, db_session):
        """The same identifier on another connector is not returned."""
        uow = get_unit_of_work(db_session)
        repo = uow.get_connector_playlist_repository()

        uid = uuid4().hex[:8]
        shared_identifier = f"shared_{uid}"
        await repo.upsert_model(
            _cp(f"Spot {uid}", shared_identifier), user_id=TEST_USER_ID
        )
        await repo.upsert_model(
            ConnectorPlaylist(
                connector_name="lastfm",
                connector_playlist_identifier=shared_identifier,
                name=f"LF {uid}",
                snapshot_id="snap",
                last_updated=datetime.now(UTC),
            ),
            user_id=TEST_USER_ID,
        )
        await db_session.flush()

        rows = await repo.find_by_identifiers(
            "lastfm", [shared_identifier], user_id=TEST_USER_ID
        )

        assert [r.connector_name for r in rows] == ["lastfm"]


class TestTwoUsersShareAPlaylist:
    """Only the tracks that a user's own fetch returned are theirs to read."""

    @pytest.fixture
    def repo(self, db_session):
        return get_unit_of_work(db_session).get_connector_playlist_repository()

    async def test_a_listing_does_not_open_tracks_that_another_user_fetched(
        self, repo, db_session
    ):
        await repo.replace_user_listing(
            "spotify", [_cp("Mix", "sp")], user_id=TEST_USER_ID
        )
        async with acting_as(db_session, "bob"):
            await repo.upsert_model(_with_tracks("Mix", "sp"), user_id="bob")

        assert await _read_back(repo, "sp") is None
        [summary] = await repo.list_summaries_by_connector(
            "spotify", user_id=TEST_USER_ID
        )
        assert summary.name == "Mix"

    async def test_a_version_that_another_user_fetched_is_a_miss(
        self, repo, db_session
    ):
        await repo.upsert_model(_with_tracks("Mix", "sp"), user_id=TEST_USER_ID)
        async with acting_as(db_session, "bob"):
            await repo.upsert_model(
                _with_tracks("Mix", "sp", snapshot_id="snap-2"), user_id="bob"
            )

        assert await _read_back(repo, "sp") is None
        await repo.upsert_model(
            _with_tracks("Mix", "sp", snapshot_id="snap-2"), user_id=TEST_USER_ID
        )
        assert (await _read_back(repo, "sp")).track_ids == ["t1"]

    async def test_a_listing_or_a_fetch_of_the_same_version_costs_nobody_a_fetch(
        self, repo, db_session
    ):
        await repo.upsert_model(_with_tracks("Mix", "sp"), user_id=TEST_USER_ID)
        async with acting_as(db_session, "bob"):
            await repo.replace_user_listing(
                "spotify", [_cp("Mix", "sp")], user_id="bob"
            )
            await repo.upsert_model(_with_tracks("Mix", "sp"), user_id="bob")

        assert (await _read_back(repo, "sp")).track_ids == ["t1"]

    async def test_a_fetch_without_tracks_leaves_the_cached_tracks(
        self, repo, db_session
    ):
        withheld = evolve(
            _cp("Mix", "sp", snapshot_id="snap-2"),
            tracks_known=False,
            track_count=None,
        )
        await repo.upsert_model(_with_tracks("Mix", "sp"), user_id=TEST_USER_ID)

        async with acting_as(db_session, "bob"):
            returned = await repo.upsert_model(withheld, user_id="bob")
            assert returned.items == []
            assert (
                await repo.find_by_identifiers("spotify", ["sp"], user_id="bob") == []
            )

        db_session.expire_all()
        assert (await _read_back(repo, "sp")).track_ids == ["t1"]


async def test_forget_without_identifiers_withdraws_one_connector(db_session):
    repo = get_unit_of_work(db_session).get_connector_playlist_repository()
    spotify = await repo.upsert_model(_cp("S", "sp"), user_id=TEST_USER_ID)
    lastfm = await repo.upsert_model(
        evolve(_cp("L", "lf"), connector_name="lastfm"), user_id=TEST_USER_ID
    )

    await repo.forget("spotify", user_id=TEST_USER_ID)

    assert not await _sees(repo, spotify.id, user_id=TEST_USER_ID)
    assert await _sees(repo, lastfm.id, user_id=TEST_USER_ID)


async def test_forget_withdraws_one_users_access(db_session):
    repo = get_unit_of_work(db_session).get_connector_playlist_repository()
    kept = await repo.upsert_model(_cp("Kept", "kept"), user_id=TEST_USER_ID)
    lost = await repo.upsert_model(_cp("Lost", "lost"), user_id=TEST_USER_ID)
    async with acting_as(db_session, "bob"):
        await repo.upsert_model(_cp("Lost", "lost"), user_id="bob")

    await repo.forget("spotify", ["lost"], user_id=TEST_USER_ID)

    assert await _sees(repo, kept.id, user_id=TEST_USER_ID)
    assert not await _sees(repo, lost.id, user_id=TEST_USER_ID)
    async with acting_as(db_session, "bob"):
        assert await _sees(repo, lost.id, user_id="bob")


async def test_get_identifiers_answers_for_one_connector(db_session):
    repo = get_unit_of_work(db_session).get_connector_playlist_repository()
    spotify = await repo.upsert_model(_cp("S", "sp"), user_id=TEST_USER_ID)
    lastfm = await repo.upsert_model(
        evolve(_cp("L", "lf"), connector_name="lastfm"), user_id=TEST_USER_ID
    )

    found = await repo.get_identifiers("spotify", [spotify.id, lastfm.id, uuid7()])

    assert found == {spotify.id: "sp"}
