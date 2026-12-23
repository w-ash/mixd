"""A first import against the real database.

Saving the canonical playlist already records its link, so the import must not
record a second one. The use case's unit tests mock both writers.
"""

from unittest.mock import AsyncMock

import pytest

from src.application.use_cases.import_connector_playlist_as_canonical import (
    run_import_connector_playlists_as_canonical,
)
from src.domain.entities.playlist_link import SyncDirection
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.infrastructure.connectors.spotify.connector import SpotifyConnector
from tests.fixtures import make_connector_playlist
from tests.integration.api.conftest import client_for

_USER = "importer"


@pytest.mark.usefixtures("empty_database")
@pytest.mark.parametrize("direction", ["pull", "push"])
async def test_a_first_import_makes_one_link_in_the_chosen_direction(
    mock_connector_provider: dict[str, object], direction: str
) -> None:
    spotify = AsyncMock(spec=SpotifyConnector)
    spotify.get_playlist.return_value = make_connector_playlist(
        connector_playlist_identifier="sp1", name="Road trip", snapshot_id="snap"
    )
    mock_connector_provider["spotify"] = spotify

    result = await run_import_connector_playlists_as_canonical(
        _USER,
        "spotify",
        [ConnectorPlaylistIdentifier("sp1")],
        sync_direction=SyncDirection(direction),
    )

    assert [f.message for f in result.failed] == []
    async with client_for(_USER) as client:
        [playlist] = (await client.get("/api/v1/playlists")).json()["data"]
        links = (await client.get(f"/api/v1/playlists/{playlist['id']}/links")).json()
    assert playlist["name"] == "Road trip"
    assert [
        (link["connector_playlist_name"], link["sync_direction"]) for link in links
    ] == [("Road trip", direction)]
