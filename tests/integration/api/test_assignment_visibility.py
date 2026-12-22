"""An apply reads only tracks that the user's own fetch has returned.

The access table starts empty after migration 066, so the first apply of every
existing assignment asks the service. What an earlier apply wrote stays unless
the service itself says that the playlist changed.
"""

from unittest.mock import AsyncMock
from uuid import UUID

from attrs import evolve
import pytest
from sqlalchemy import delete, select

from src.application.runner import execute_use_case
from src.application.use_cases.apply_playlist_assignments import (
    ApplyPlaylistAssignmentsResult,
    run_apply_playlist_assignments,
)
from src.application.use_cases.create_playlist_assignment import (
    run_create_playlist_assignment,
)
from src.application.use_cases.refresh_connector_playlists import (
    run_refresh_connector_playlists,
)
from src.domain.entities import ConnectorPlaylist
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import PlaylistAccessRefusedError, ServiceUnavailableError
from src.infrastructure.connectors.spotify.connector import SpotifyConnector
from src.infrastructure.persistence.database.models import (
    DBConnectorPlaylist,
    DBPlaylistAssignment,
    DBTrackTag,
    DBUserConnectorPlaylist,
)
from src.infrastructure.persistence.database.system_engine import get_system_session
from tests.fixtures import make_connector_playlist, make_connector_playlist_item
from tests.fixtures.db_seeds import commit_mapped_track
from tests.integration.api.conftest import client_for

ALICE = "alice"
BOB = "bob"

_PICKER = "/api/v1/connectors/spotify/playlists"


def _playlist(
    identifier: str, *track_ids: str, snapshot_id: str = "snap"
) -> ConnectorPlaylist:
    return make_connector_playlist(
        [
            make_connector_playlist_item(track_id, position)
            for position, track_id in enumerate(track_ids)
        ],
        connector_playlist_identifier=identifier,
        name=identifier,
        snapshot_id=snapshot_id,
        raw_metadata={"total_tracks": len(track_ids)},
    )


_MIX = _playlist("mix", "t1")
_LINKED = _playlist("linked", "t2")


def _without_tracks(playlist: ConnectorPlaylist) -> ConnectorPlaylist:
    """The playlist as a listing, or a fetch that withholds the tracks, has it."""
    return evolve(
        playlist, items=[], tracks_known=False, raw_metadata={"total_tracks": None}
    )


def _serve(spotify: AsyncMock, *playlists: ConnectorPlaylist) -> None:
    """The account returns these playlists by identifier, and refuses others."""
    by_id = {p.connector_playlist_identifier: p for p in playlists}

    def get_playlist(cid: str, **_: object) -> ConnectorPlaylist:
        if cid not in by_id:
            raise PlaylistAccessRefusedError("spotify", cid)
        return by_id[cid]

    spotify.get_playlist.reset_mock()
    spotify.get_playlist.side_effect = get_playlist


async def _fetch_as(user_id: str, spotify: AsyncMock, *playlists: ConnectorPlaylist):
    """Let the user's account return these playlists by identifier, with tracks."""
    _serve(spotify, *playlists)
    result = await run_refresh_connector_playlists(
        user_id,
        "spotify",
        [
            ConnectorPlaylistIdentifier(p.connector_playlist_identifier)
            for p in playlists
        ],
        force=True,
    )
    assert not result.failed
    spotify.get_playlist.reset_mock()


async def _tags() -> set[str]:
    """The tags on Alice's tracks. Each playlist's assignment has its own tag."""
    async with get_system_session() as session:
        return set((await session.scalars(select(DBTrackTag.tag))).all())


async def _alice_can_see() -> set[str]:
    async with get_system_session() as session:
        rows = await session.scalars(
            select(DBConnectorPlaylist.connector_playlist_identifier)
            .join(DBUserConnectorPlaylist)
            .where(DBUserConnectorPlaylist.user_id == ALICE)
        )
        return set(rows.all())


async def _apply() -> ApplyPlaylistAssignmentsResult:
    return await run_apply_playlist_assignments(ALICE)


@pytest.fixture
async def spotify(
    empty_database: None, mock_connector_provider: dict[str, object]
) -> AsyncMock:
    """Alice has two applied assignments, and no access rows, as after 066."""
    stub = AsyncMock(spec=SpotifyConnector)
    stub.parse_playlist_identifier.side_effect = lambda raw: raw
    mock_connector_provider["spotify"] = stub
    for track_id in ("t1", "t2"):
        await commit_mapped_track(ALICE, "spotify", track_id, duration_ms=200_000)
    await _fetch_as(ALICE, stub, _MIX, _LINKED)

    async def ids(uow) -> dict[str, UUID]:
        async with uow:
            repo = uow.get_connector_playlist_repository()
            rows = await repo.list_summaries_by_connector("spotify", user_id=ALICE)
            return {row.name: row.id for row in rows}

    db_ids = await execute_use_case(ids, user_id=ALICE)
    for name, db_id in db_ids.items():
        _ = await run_create_playlist_assignment(
            ALICE, db_id, "add_tag", f"from:{name}"
        )
    _ = await _apply()
    assert await _tags() == {"from:mix", "from:linked"}
    await _forget_everything()
    return stub


async def _forget_everything() -> None:
    async with get_system_session() as session:
        await session.execute(delete(DBUserConnectorPlaylist))
        await session.commit()


async def _assignment_id(tag: str) -> UUID:
    async with get_system_session() as session:
        return (
            await session.scalars(
                select(DBPlaylistAssignment.id).where(
                    DBPlaylistAssignment.action_value == tag
                )
            )
        ).one()


class TestFirstApplyAfterTheDeploy:
    async def test_the_service_is_asked_once_for_each_playlist(
        self, spotify: AsyncMock
    ) -> None:
        _serve(spotify, _MIX, _LINKED)

        result = await _apply()

        assert (result.assignments_processed, result.tags_cleared) == (2, 0)
        assert list(result.skipped) == []
        assert await _tags() == {"from:mix", "from:linked"}
        assert spotify.get_playlist.await_count == 2

        _ = await _apply()
        assert spotify.get_playlist.await_count == 2

    async def test_a_playlist_that_the_service_refuses_is_skipped(
        self, spotify: AsyncMock
    ) -> None:
        _serve(spotify, _MIX)

        result = await _apply()

        assert result.assignments_processed == 1
        assert [f.connector_playlist_identifier for f in result.skipped] == ["linked"]
        assert await _tags() == {"from:mix", "from:linked"}
        assert await _alice_can_see() == {"mix"}

    async def test_an_outage_skips_every_playlist_and_keeps_every_tag(
        self, spotify: AsyncMock
    ) -> None:
        spotify.get_playlist.side_effect = ServiceUnavailableError("Spotify is down")

        result = await _apply()

        assert result.assignments_processed == 0
        assert [f.message for f in result.skipped] == ["Spotify is down"] * 2
        assert await _tags() == {"from:mix", "from:linked"}

    @pytest.mark.parametrize(
        ("error", "status"),
        [
            (PlaylistAccessRefusedError("spotify", "mix"), 404),
            (ServiceUnavailableError("Spotify is down"), 503),
        ],
        ids=["refused", "outage"],
    )
    async def test_applying_one_assignment_answers_with_the_reason(
        self, spotify: AsyncMock, error: Exception, status: int
    ) -> None:
        spotify.get_playlist.side_effect = error
        assignment_id = await _assignment_id("from:mix")

        async with client_for(ALICE) as client:
            response = await client.post(
                f"/api/v1/playlist-assignments/{assignment_id}/apply"
            )

        assert response.status_code == status
        assert response.json()["error"]["message"] == str(error)
        assert await _tags() == {"from:mix", "from:linked"}

    async def test_tracks_that_the_service_withholds_do_not_clear_the_tags(
        self, spotify: AsyncMock
    ) -> None:
        """Spotify returns only metadata for a playlist of another owner."""
        _serve(spotify, _MIX, _without_tracks(_LINKED))

        result = await _apply()

        assert [f.connector_playlist_identifier for f in result.skipped] == ["linked"]
        assert await _tags() == {"from:mix", "from:linked"}


async def test_a_changed_playlist_reaches_the_next_apply(spotify: AsyncMock) -> None:
    """The listing has the new version, so the cached tracks are out of date."""
    await _fetch_as(ALICE, spotify, _MIX, _LINKED)
    emptied = _playlist("mix", snapshot_id="snap-2")
    spotify.fetch_user_playlists.return_value = [_without_tracks(emptied)]
    _serve(spotify, emptied, _LINKED)
    async with client_for(ALICE) as client:
        _ = await client.get(_PICKER, params={"force_refresh": True})

    result = await _apply()

    assert (result.assignments_processed, result.tags_cleared) == (2, 1)
    assert await _tags() == {"from:linked"}
    spotify.get_playlist.assert_awaited_once_with("mix", on_page=None)


class TestAnotherUserFetchedIt:
    """Alice fetched the playlist; then Bob's sync cached a newer version."""

    @pytest.fixture(autouse=True)
    async def bobs_version(self, spotify: AsyncMock) -> None:
        await _fetch_as(ALICE, spotify, _MIX, _LINKED)
        await _fetch_as(BOB, spotify, _playlist("linked", "t1", snapshot_id="snap-2"))

    async def test_a_refusal_withdraws_alices_access_and_not_bobs(
        self, spotify: AsyncMock
    ) -> None:
        _serve(spotify, _MIX)

        result = await _apply()

        assert [f.connector_playlist_identifier for f in result.skipped] == ["linked"]
        assert await _tags() == {"from:mix", "from:linked"}
        assert await _alice_can_see() == {"mix"}
        async with get_system_session() as session:
            bobs = await session.scalars(
                select(DBUserConnectorPlaylist.user_id).where(
                    DBUserConnectorPlaylist.user_id == BOB
                )
            )
            assert bobs.all() == [BOB]

    async def test_an_outage_keeps_the_access_but_not_bobs_tracks(
        self, spotify: AsyncMock
    ) -> None:
        spotify.get_playlist.side_effect = ServiceUnavailableError("Spotify is down")

        result = await _apply()

        assert [f.message for f in result.skipped] == ["Spotify is down"]
        assert await _tags() == {"from:mix", "from:linked"}
        assert await _alice_can_see() == {"mix", "linked"}


async def test_an_assignment_on_a_refused_playlist_can_be_removed(
    spotify: AsyncMock,
) -> None:
    spotify.fetch_user_playlists.return_value = [_without_tracks(_MIX)]
    _serve(spotify, _MIX)
    _ = await _apply()

    async with client_for(ALICE) as client:
        before = (await client.get(_PICKER)).json()["data"]
        lost = next(r for r in before if r["connector_playlist_identifier"] == "linked")
        [assignment] = lost["current_assignments"]
        removed = await client.delete(
            f"/api/v1/playlist-assignments/{assignment['assignment_id']}"
        )
        after = (await client.get(_PICKER)).json()["data"]

    assert (lost["name"], lost["owner"], lost["track_count"]) == ("linked", None, 0)
    assert assignment["action_value"] == "from:linked"
    assert removed.status_code == 204
    assert [r["name"] for r in after] == ["mix"]


async def test_a_refused_link_sync_withdraws_the_access(spotify: AsyncMock) -> None:
    """The sync's own work rolls back; the withdrawal must survive that."""
    spotify.get_playlist.side_effect = None
    spotify.get_playlist.return_value = _LINKED
    async with client_for(ALICE) as client:
        created = await client.post("/api/v1/playlists", json={"name": "Mine"})
        playlist_id = created.json()["id"]
        link = await client.post(
            f"/api/v1/playlists/{playlist_id}/links",
            json={"connector": "spotify", "connector_playlist_identifier": "linked"},
        )
        assert await _alice_can_see() == {"linked"}
        spotify.get_playlist.side_effect = PlaylistAccessRefusedError(
            "spotify", "linked"
        )

        preview = await client.get(
            f"/api/v1/playlists/{playlist_id}/links/{link.json()['id']}/sync/preview"
        )

    assert preview.status_code == 404
    assert await _alice_can_see() == set()
