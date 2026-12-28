"""How each service with ``playback`` answers about the user's player.

The contract suite runs the same cases over all of them. A service joins with one
entry in ``SERVICE_PLAYERS``.
"""

from collections.abc import Callable, Mapping
from typing import Final

from attrs import define
import httpx2

from src.application.connector_protocols import PlaybackController
from src.infrastructure.connectors.spotify.connector import SpotifyConnector
from tests.fixtures.service_search import Answer, http_client

PLAYING_SONG_ID: Final = "airbag".ljust(22, "0")


@define(frozen=True, slots=True)
class ServicePlayer:
    """One service's player, and its answers. ``song`` is Airbag, 12 seconds in."""

    connector: Callable[[Answer], PlaybackController]
    song: httpx2.Response
    nothing: httpx2.Response
    refused: httpx2.Response
    no_device: httpx2.Response


def _spotify(answer: Answer) -> SpotifyConnector:
    connector = SpotifyConnector()
    connector._client._client = http_client(answer)
    connector._client._player_auth = httpx2.Auth()
    return connector


SERVICE_PLAYERS: Final[Mapping[str, ServicePlayer]] = {
    "spotify": ServicePlayer(
        _spotify,
        song=httpx2.Response(
            200,
            json={
                "is_playing": True,
                "progress_ms": 12_000,
                "currently_playing_type": "track",
                "item": {
                    "id": PLAYING_SONG_ID,
                    "type": "track",
                    "name": "Airbag",
                    "artists": [{"id": "artist-1", "name": "Radiohead"}],
                },
            },
        ),
        nothing=httpx2.Response(204),
        refused=httpx2.Response(403),
        no_device=httpx2.Response(404),
    ),
}
