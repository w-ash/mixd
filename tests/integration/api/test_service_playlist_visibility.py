"""A user sees only the service playlists that their own account has shown them.

``connector_playlists`` is one cache for all users, so row-level security cannot
hide a row of it. Alice's account lists a private playlist; Bob's does not.
"""

from unittest.mock import AsyncMock

import pytest

from src.application.chat.dispatchers.playlists import handle_query_playlists
from src.application.chat.protocols import ToolContext
from src.application.use_cases.import_connector_playlist_as_canonical import (
    run_import_connector_playlists_as_canonical,
)
from src.application.use_cases.refresh_connector_playlists import (
    run_refresh_connector_playlists,
)
from src.domain.entities import ConnectorPlaylist
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import PlaylistAccessRefusedError
from src.infrastructure.connectors.spotify.connector import SpotifyConnector
from tests.fixtures import make_connector_playlist
from tests.integration.api.conftest import client_for

ALICE = "alice"
BOB = "bob"
SECRET = ConnectorPlaylistIdentifier("alice-secret")

_PICKER = "/api/v1/connectors/spotify/playlists"


_REFUSED = PlaylistAccessRefusedError("spotify", SECRET)


def _playlist(identifier: str, name: str) -> ConnectorPlaylist:
    return make_connector_playlist(
        connector_playlist_identifier=identifier,
        name=name,
        snapshot_id="snap",
        is_public=False,
    )


_SECRET_PLAYLIST = _playlist(SECRET, "Alice's secret")
_SHARED_PLAYLIST = _playlist("shared", "Shared mix")


@pytest.fixture
def spotify(
    empty_database: None, mock_connector_provider: dict[str, object]
) -> AsyncMock:
    """Spotify, for the account of whoever makes the next call."""
    stub = AsyncMock(spec=SpotifyConnector)
    stub.fetch_user_playlists.return_value = []
    stub.get_playlist.side_effect = _REFUSED
    stub.parse_playlist_identifier.side_effect = lambda raw: raw
    mock_connector_provider["spotify"] = stub
    return stub


async def _pick(
    spotify: AsyncMock, user_id: str, *account: ConnectorPlaylist, refresh: bool = False
) -> dict[str, object]:
    """Open the import picker as a user whose account lists these playlists."""
    spotify.fetch_user_playlists.return_value = list(account)
    async with client_for(user_id) as client:
        response = await client.get(_PICKER, params={"force_refresh": refresh})
    assert response.status_code == 200, response.text
    return response.json()


def _names(listing: dict[str, object]) -> list[str]:
    return [row["name"] for row in listing["data"]]


@pytest.fixture
async def secret_db_id(spotify: AsyncMock) -> str:
    """Alice's account has listed her private playlist and has its tracks cached."""
    spotify.get_playlist.side_effect = None
    spotify.get_playlist.return_value = _SECRET_PLAYLIST
    _ = await run_refresh_connector_playlists(ALICE, "spotify", [SECRET])
    spotify.get_playlist.side_effect = _REFUSED
    listing = await _pick(spotify, ALICE, _SECRET_PLAYLIST)
    return listing["data"][0]["connector_playlist_db_id"]


@pytest.mark.usefixtures("secret_db_id")
class TestAnotherUsersPlaylistStaysHidden:
    async def test_in_the_import_picker(self, spotify: AsyncMock) -> None:
        first = await _pick(spotify, BOB, _SHARED_PLAYLIST)
        cached = await _pick(spotify, BOB)

        assert (first["from_cache"], _names(first)) == (False, ["Shared mix"])
        assert (cached["from_cache"], _names(cached)) == (True, ["Shared mix"])

    async def test_in_the_chat_and_mcp_tool(self, spotify: AsyncMock) -> None:
        spotify.fetch_user_playlists.return_value = [_SHARED_PLAYLIST]

        result = await handle_query_playlists(
            {"source": "connector", "connector": "spotify"}, ToolContext(user_id=BOB)
        )

        ids = [row["connector_playlist_id"] for row in result["playlists"]]
        assert ids == ["shared"]

    async def test_from_an_import_that_the_service_refuses(self) -> None:
        result = await run_import_connector_playlists_as_canonical(
            BOB, "spotify", [SECRET]
        )

        assert result.succeeded == []
        assert [f.message for f in result.failed] == [str(_REFUSED)]

    async def test_from_a_refresh_that_the_service_refuses(self) -> None:
        result = await run_refresh_connector_playlists(BOB, "spotify", [SECRET])

        assert result.skipped_unchanged == []
        assert [f.connector_playlist_identifier for f in result.failed] == [SECRET]

    async def test_from_an_assignment(self, secret_db_id: str) -> None:
        """An assignment would tag Bob's tracks that are in Alice's playlist."""
        async with client_for(BOB) as client:
            response = await client.post(
                "/api/v1/playlist-assignments",
                json={
                    "connector_playlist_id": secret_db_id,
                    "action_type": "add_tag",
                    "action_value": "mood:chill",
                },
            )

        assert response.status_code == 404


class TestTheServiceConfirmsAccess:
    @pytest.mark.usefixtures("secret_db_id")
    async def test_an_unseen_playlist_can_be_linked_and_then_shows(
        self, spotify: AsyncMock
    ) -> None:
        async with client_for(BOB) as client:
            created = await client.post("/api/v1/playlists", json={"name": "Mine"})
            spotify.get_playlist.side_effect = None
            spotify.get_playlist.return_value = _SECRET_PLAYLIST
            response = await client.post(
                f"/api/v1/playlists/{created.json()['id']}/links",
                json={"connector": "spotify", "connector_playlist_identifier": SECRET},
            )

        assert response.status_code == 201, response.text
        [row] = (await _pick(spotify, BOB))["data"]
        assert (row["name"], row["import_status"]) == ("Alice's secret", "imported")

    async def test_an_unseen_playlist_can_be_refreshed_by_identifier(
        self, spotify: AsyncMock, secret_db_id: str
    ) -> None:
        spotify.get_playlist.side_effect = None
        spotify.get_playlist.return_value = _SECRET_PLAYLIST

        result = await run_refresh_connector_playlists(BOB, "spotify", [SECRET])

        assert list(result.succeeded) == [SECRET]

    async def test_one_known_playlist_does_not_stand_for_the_whole_account(
        self, spotify: AsyncMock
    ) -> None:
        """The picker must list the account, not show one row."""
        spotify.get_playlist.side_effect = None
        spotify.get_playlist.return_value = _playlist("by-link", "By link")
        _ = await run_refresh_connector_playlists(
            BOB, "spotify", [ConnectorPlaylistIdentifier("by-link")]
        )

        listing = await _pick(spotify, BOB, _SHARED_PLAYLIST)

        assert listing["from_cache"] is False
        assert _names(listing) == ["By link", "Shared mix"]


async def test_a_refresh_drops_a_playlist_for_one_user_only(
    spotify: AsyncMock,
) -> None:
    both = (_SECRET_PLAYLIST, _SHARED_PLAYLIST)
    _ = await _pick(spotify, ALICE, *both)
    _ = await _pick(spotify, BOB, *both)

    after_refresh = await _pick(spotify, BOB, _SECRET_PLAYLIST, refresh=True)

    assert _names(after_refresh) == ["Alice's secret"]
    assert _names(await _pick(spotify, BOB)) == ["Alice's secret"]
    assert _names(await _pick(spotify, ALICE)) == ["Alice's secret", "Shared mix"]


async def test_a_lost_playlist_with_an_assignment_is_marked_and_can_be_cleared(
    spotify: AsyncMock,
) -> None:
    spotify.get_playlist.side_effect = None
    spotify.get_playlist.return_value = _SECRET_PLAYLIST
    both = (_SECRET_PLAYLIST, _SHARED_PLAYLIST)
    rows = (await _pick(spotify, BOB, *both))["data"]
    assert [row["accessible"] for row in rows] == [True, True]
    [secret] = [r for r in rows if r["connector_playlist_identifier"] == SECRET]
    async with client_for(BOB) as client:
        created = await client.post(
            "/api/v1/playlist-assignments",
            json={
                "connector_playlist_id": secret["connector_playlist_db_id"],
                "action_type": "add_tag",
                "action_value": "mood:chill",
            },
        )
    assert created.status_code == 201, created.text

    rows = (await _pick(spotify, BOB, _SHARED_PLAYLIST, refresh=True))["data"]

    assert {row["name"]: row["accessible"] for row in rows} == {
        "Shared mix": True,
        SECRET: False,
    }
    [lost] = [row for row in rows if not row["accessible"]]
    [assignment] = lost["current_assignments"]
    async with client_for(BOB) as client:
        removed = await client.delete(
            f"/api/v1/playlist-assignments/{assignment['assignment_id']}"
        )
    assert removed.status_code == 204
    assert _names(await _pick(spotify, BOB)) == ["Shared mix"]


async def test_two_users_can_make_the_same_assignment_on_one_playlist(
    spotify: AsyncMock,
) -> None:
    spotify.get_playlist.side_effect = None
    spotify.get_playlist.return_value = _SHARED_PLAYLIST
    processed = []
    for user_id in (ALICE, BOB):
        [row] = (await _pick(spotify, user_id, _SHARED_PLAYLIST))["data"]
        async with client_for(user_id) as client:
            response = await client.post(
                "/api/v1/playlist-assignments",
                json={
                    "connector_playlist_id": row["connector_playlist_db_id"],
                    "action_type": "add_tag",
                    "action_value": "mood:chill",
                },
            )
        processed.append(response.json()["result"]["assignments_processed"])

    assert processed == [1, 1]
    for user_id in (ALICE, BOB):
        [row] = (await _pick(spotify, user_id))["data"]
        assert [a["action_value"] for a in row["current_assignments"]] == ["mood:chill"]


async def test_a_disconnect_forgets_the_accounts_playlists(spotify: AsyncMock) -> None:
    """The next account can be a different one."""
    for user_id in (ALICE, BOB):
        _ = await _pick(spotify, user_id, _SHARED_PLAYLIST)

    async with client_for(ALICE) as client:
        response = await client.delete("/api/v1/connectors/spotify/token")

    assert response.status_code == 204
    after = await _pick(spotify, ALICE)
    assert (after["from_cache"], after["data"]) == (False, [])
    assert _names(await _pick(spotify, BOB)) == ["Shared mix"]
