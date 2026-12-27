"""Which albums join: on an import, in the SQL of migration 068, and in a run.

The pairs are the domain rule's own table. An import must decide them as the
rule does, through real rows. The SQL and the run read what an older release
stored, which never says what is an album and what is a single: both must keep
every pair apart.
"""

from uuid import UUID, uuid7

from attrs import evolve
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.album_placement import (
    place_library_tracks,
    place_library_tracks_by_name,
)
from src.application.use_cases.relink_connector_track import (
    RelinkConnectorTrackCommand,
    RelinkConnectorTrackUseCase,
)
from src.application.use_cases.unlink_connector_track import (
    UnlinkConnectorTrackCommand,
    UnlinkConnectorTrackUseCase,
)
from src.domain.entities import ConnectorArtistCredit, ConnectorTrack
from src.domain.entities.album_facts import AlbumFacts
from src.infrastructure.persistence.database.backfills import (
    backfill_albums_sql,
    backfill_connector_albums_sql,
    backfill_connector_track_albums_sql,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID
from tests.fixtures.album_pairs import ALBUM_PAIRS, Edition, Pair
from tests.fixtures.tenants import as_owner


def _payload(track: str, edition: Edition, album_id: str | None) -> ConnectorTrack:
    """One track of a service album; without an id it only names the album."""
    credits = tuple(
        ConnectorArtistCredit(credited_name=name, connector_artist_identifier=own_id)
        for name, own_id in zip(edition.artists, edition.ids(), strict=True)
    )
    return ConnectorTrack(
        connector_name=edition.service,
        connector_track_identifier=f"trk-{uuid7()}",
        title=track,
        artists=credits,
        album=edition.title,
        album_identifier=album_id,
        album_artists=credits if edition.states_credit and album_id else (),
        album_facts=edition.facts() if album_id else AlbumFacts(),
        # What an older release stored: the album's id and title, and no format.
        raw_metadata={"album": {"id": album_id, "name": edition.title}}
        if album_id
        else {},
    )


_OKC = Edition("OK Computer")


def _lastfm(track: str, title: str = "OK Computer") -> ConnectorTrack:
    return _payload(track, Edition(title, service="lastfm"), None)


async def _import(session: AsyncSession, *payloads: ConnectorTrack) -> None:
    by_connector: dict[str, list[ConnectorTrack]] = {}
    for payload in payloads:
        by_connector.setdefault(payload.connector_name, []).append(payload)
    for connector, batch in by_connector.items():
        _ = await TrackResolutionService().ingest(
            connector, batch, get_unit_of_work(session), user_id=TEST_USER_ID
        )
    session.expire_all()


async def _shelves(session: AsyncSession) -> tuple[set[frozenset[str]], set[str]]:
    """The track titles on each album, and those on none."""
    rows = await session.execute(
        sa.text(
            "SELECT album_id, array_agg(title) FROM tracks "
            "WHERE user_id = :user GROUP BY album_id"
        ),
        {"user": TEST_USER_ID},
    )
    shelves = {album_id: frozenset(titles) for album_id, titles in rows}
    unplaced = shelves.pop(None, frozenset())
    return set(shelves.values()), set(unplaced)


async def _forget_albums(session: AsyncSession) -> None:
    """Leave the rows as a release before albums does: no service album, no format."""
    async with as_owner(session):
        for statement in (
            "UPDATE tracks SET album_id = NULL",
            "DELETE FROM albums",
            "DELETE FROM connector_albums",
        ):
            _ = await session.execute(sa.text(statement))
    session.expire_all()


async def _backfill(session: AsyncSession) -> None:
    async with as_owner(session):
        every_row = {"connector_track_ids": None}
        for statement in (
            backfill_connector_albums_sql(),
            backfill_connector_track_albums_sql(),
        ):
            _ = await session.execute(sa.text(statement), every_row)
        _ = await session.execute(sa.text(backfill_albums_sql()))
    session.expire_all()


_TOGETHER = ({frozenset({"One", "Other"})}, set())
_APART = ({frozenset({"One"}), frozenset({"Other"})}, set())


@pytest.mark.parametrize("pair", ALBUM_PAIRS, ids=lambda pair: pair.id)
async def test_a_pair_joins_on_an_import_and_never_without_a_format(
    db_session: AsyncSession, pair: Pair
):
    await _import(db_session, _payload("One", pair.one, "al-one"))
    await _import(db_session, _payload("Other", pair.other, "al-other"))

    assert await _shelves(db_session) == (_TOGETHER if pair.joins else _APART)

    await _forget_albums(db_session)
    await _backfill(db_session)

    assert await _shelves(db_session) == _APART

    await _forget_albums(db_session)
    _ = await place_library_tracks(get_unit_of_work(db_session), user_id=TEST_USER_ID)

    assert await _shelves(db_session) == _APART


async def test_a_run_reads_the_format_that_a_stored_song_states(
    db_session: AsyncSession,
):
    for track, title in (("One", "OK Computer"), ("Other", "OK Computer (Deluxe)")):
        payload = _payload(track, Edition(title), f"al-{track}")
        dump = {
            "id": f"al-{track}",
            "name": title,
            "album_type": "album",
            "artists": [{"id": "radiohead", "name": "Radiohead"}],
        }
        await _import(db_session, evolve(payload, raw_metadata={"album": dump}))
    await _forget_albums(db_session)

    _ = await place_library_tracks(get_unit_of_work(db_session), user_id=TEST_USER_ID)

    assert await _shelves(db_session) == _TOGETHER


async def test_the_backfill_and_a_run_place_the_same_tracks(db_session: AsyncSession):
    await _import(
        db_session,
        _payload("Airbag", _OKC, "okc"),
        _payload("Lucky", _OKC, "okc"),
        _payload("Loser", Edition("Now 45", ("Beck",)), "now"),
        _payload("Mushaboom", Edition("Now 45", ("Feist",)), "now"),
        _payload("Idioteque", Edition("Kid A"), None),
    )
    expected = (
        {frozenset({"Airbag", "Lucky"}), frozenset({"Loser", "Mushaboom"})},
        # Nothing but a name puts it on an album.
        {"Idioteque"},
    )
    await _forget_albums(db_session)
    await _backfill(db_session)
    assert await _shelves(db_session) == expected

    await _forget_albums(db_session)
    uow = get_unit_of_work(db_session)

    assert await place_library_tracks(uow, user_id=TEST_USER_ID) == 4
    assert await _shelves(db_session) == expected
    # Nothing is left to do.
    assert await place_library_tracks(uow, user_id=TEST_USER_ID) == 0
    assert await place_library_tracks_by_name(uow, user_id=TEST_USER_ID) == 0


class TestOneAlbumPage:
    """The story: Spotify, its deluxe edition, Tidal, and Last.fm."""

    async def test_every_service_leads_to_one_album(self, db_session: AsyncSession):
        deluxe = Edition("OK Computer (Deluxe Edition)", released="2009")
        tidal = Edition("OK Computer", service="tidal", states_credit=False)
        await _import(db_session, _payload("Airbag", _OKC, "sp"))
        await _import(db_session, _payload("Lull", deluxe, "sp-deluxe"))
        await _import(db_session, _payload("Lucky", tidal, "td"))
        await _import(db_session, _lastfm("Let Down"))

        assert await _shelves(db_session) == (
            {frozenset({"Airbag", "Lull", "Lucky", "Let Down"})},
            set(),
        )
        mapped = await db_session.execute(
            sa.text(
                "SELECT connector_name, is_primary, match_method FROM album_mappings "
                "ORDER BY connector_name, is_primary DESC"
            )
        )
        assert [tuple(row) for row in mapped] == [
            ("spotify", True, "direct"),
            ("spotify", False, "artist_title"),
            ("tidal", True, "artist_title"),
        ]

    async def test_a_name_alone_mints_no_album(self, db_session: AsyncSession):
        await _import(db_session, _lastfm("Let Down"))
        uow = get_unit_of_work(db_session)
        assert await place_library_tracks_by_name(uow, user_id=TEST_USER_ID) == 0

        assert await _shelves(db_session) == (set(), {"Let Down"})

        # The album comes later, and the next run finds the track.
        await _import(db_session, _payload("Airbag", _OKC, "sp"))
        assert await place_library_tracks_by_name(uow, user_id=TEST_USER_ID) == 1
        assert await _shelves(db_session) == (
            {frozenset({"Airbag", "Let Down"})},
            set(),
        )


class TestAMappingThatMoves:
    """A service record that leaves a track takes the album it states with it."""

    async def _track(self, session: AsyncSession, title: str) -> UUID:
        found = await session.scalar(
            sa.text("SELECT id FROM tracks WHERE title = :title"), {"title": title}
        )
        assert found is not None
        return found

    async def _library(self, session: AsyncSession) -> tuple[UUID, UUID, UUID]:
        """Two tracks on one album, and one on none: a mapping and both tracks.

        A track takes its album name from the record that made it. After that
        record leaves, the name would lead back to the same album.
        """
        await _import(
            session,
            _payload("Airbag", _OKC, "okc"),
            _payload("Lucky", _OKC, "okc"),
        )
        await _import(session, _lastfm("Idioteque", "Kid A"))
        assert await _shelves(session) == (
            {frozenset({"Airbag", "Lucky"})},
            {"Idioteque"},
        )
        holder = await self._track(session, "Airbag")
        mapping = await session.scalar(
            sa.text("SELECT id FROM track_mappings WHERE track_id = :id"),
            {"id": holder},
        )
        session.expire_all()
        return mapping, holder, await self._track(session, "Idioteque")

    async def test_a_relink_moves_the_album_too(self, db_session: AsyncSession):
        mapping, holder, target = await self._library(db_session)

        _ = await RelinkConnectorTrackUseCase().execute(
            RelinkConnectorTrackCommand(
                user_id=TEST_USER_ID,
                mapping_id=mapping,
                new_track_id=target,
                current_track_id=holder,
            ),
            get_unit_of_work(db_session),
        )

        expected = ({frozenset({"Lucky", "Idioteque"})}, {"Airbag"})
        assert await _shelves(db_session) == expected
        # Nor does the next run put it back.
        _ = await place_library_tracks_by_name(
            get_unit_of_work(db_session), user_id=TEST_USER_ID
        )
        assert await _shelves(db_session) == expected

    async def test_an_unlink_gives_the_album_to_the_new_track(
        self, db_session: AsyncSession
    ):
        mapping, holder, _ = await self._library(db_session)

        result = await UnlinkConnectorTrackUseCase().execute(
            UnlinkConnectorTrackCommand(
                user_id=TEST_USER_ID, mapping_id=mapping, current_track_id=holder
            ),
            get_unit_of_work(db_session),
        )

        placed = await db_session.execute(
            sa.text(
                "SELECT t.id, a.title FROM tracks t "
                "LEFT JOIN albums a ON a.id = t.album_id WHERE t.title = 'Airbag'"
            )
        )
        assert {tuple(row) for row in placed} == {
            (holder, None),
            (result.orphan_track_id, "OK Computer"),
        }

    async def test_a_track_that_another_service_keeps_there_stays(
        self, db_session: AsyncSession
    ):
        mapping, holder, target = await self._library(db_session)
        tidal = Edition("OK Computer", service="tidal", states_credit=False)
        await _import(db_session, _payload("No Surprises", tidal, "td"))
        _ = await db_session.execute(
            sa.text(
                "UPDATE track_mappings SET track_id = :holder "
                "WHERE connector_name = 'tidal'"
            ),
            {"holder": holder},
        )
        db_session.expire_all()

        _ = await RelinkConnectorTrackUseCase().execute(
            RelinkConnectorTrackCommand(
                user_id=TEST_USER_ID,
                mapping_id=mapping,
                new_track_id=target,
                current_track_id=holder,
            ),
            get_unit_of_work(db_session),
        )

        assert await _shelves(db_session) == (
            {frozenset({"Airbag", "Lucky", "Idioteque", "No Surprises"})},
            set(),
        )

    async def test_a_name_that_another_service_gives_too_keeps_the_track(
        self, db_session: AsyncSession
    ):
        mapping, holder, target = await self._library(db_session)
        await _import(db_session, _lastfm("Airbag (Last.fm)"))
        _ = await db_session.execute(
            sa.text(
                "UPDATE track_mappings SET track_id = :holder WHERE track_id = "
                "(SELECT id FROM tracks WHERE title = 'Airbag (Last.fm)')"
            ),
            {"holder": holder},
        )
        db_session.expire_all()

        _ = await RelinkConnectorTrackUseCase().execute(
            RelinkConnectorTrackCommand(
                user_id=TEST_USER_ID,
                mapping_id=mapping,
                new_track_id=target,
                current_track_id=holder,
            ),
            get_unit_of_work(db_session),
        )

        shelves, _ = await _shelves(db_session)
        assert shelves == {
            frozenset({"Airbag", "Airbag (Last.fm)", "Lucky", "Idioteque"})
        }

    @pytest.mark.parametrize("play_came_first", [False, True])
    async def test_a_play_that_only_copied_the_name_does_not_keep_it(
        self, db_session: AsyncSession, play_came_first: bool
    ):
        """The resolver stores a play with the track's own album name.

        The name is the play's own only when its record made the track.
        """
        mapping, holder, _ = await self._library(db_session)
        uow = get_unit_of_work(db_session)
        _ = await uow.get_connector_repository().map_track_to_connector(
            await uow.get_track_repository().get_track_by_id(
                holder, user_id=TEST_USER_ID
            ),
            "lastfm",
            f"play-{uuid7()}",
            match_method="lastfm_import",
            confidence=90,
            metadata={"artist_name": "Radiohead", "track_name": "Airbag"},
        )
        if play_came_first:
            _ = await db_session.execute(
                sa.text(
                    "UPDATE connector_tracks SET created_at = now() - interval '1 day' "
                    "WHERE raw_metadata ? 'track_name'"
                )
            )
        db_session.expire_all()

        _ = await UnlinkConnectorTrackUseCase().execute(
            UnlinkConnectorTrackCommand(
                user_id=TEST_USER_ID, mapping_id=mapping, current_track_id=holder
            ),
            get_unit_of_work(db_session),
        )

        named, placed = (
            await db_session.execute(
                sa.text(
                    "SELECT album, album_id IS NOT NULL FROM tracks WHERE id = :id"
                ),
                {"id": holder},
            )
        ).one()
        assert (named, placed) == (
            ("OK Computer", True) if play_came_first else (None, False)
        )
