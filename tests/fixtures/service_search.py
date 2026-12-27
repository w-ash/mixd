"""What each service answers when mixd looks for a song there.

``SERVICE_SEARCH`` builds each real matching provider over an API that the test
answers for. The contract suite runs the same cases over all of them: a service that
finds songs joins with one entry.
"""

from collections.abc import Callable, Mapping
from typing import Final

from attrs import define
import httpx2

from src.infrastructure.connectors._shared.matching_provider import BaseMatchingProvider
from src.infrastructure.connectors.apple.client import AppleMusicAPIClient
from src.infrastructure.connectors.apple.matching_provider import (
    AppleMusicMatchingProvider,
)
from src.infrastructure.connectors.lastfm import LastFMConnector
from src.infrastructure.connectors.lastfm.matching_provider import LastFMProvider
from src.infrastructure.connectors.musicbrainz.connector import MusicBrainzConnector
from src.infrastructure.connectors.musicbrainz.matching_provider import (
    MusicBrainzProvider,
)
from src.infrastructure.connectors.spotify import SpotifyConnector
from src.infrastructure.connectors.spotify.matching_provider import SpotifyProvider
from src.infrastructure.connectors.tidal.client import TidalAPIClient
from src.infrastructure.connectors.tidal.matching_provider import TidalMatchingProvider

type Answer = Callable[[httpx2.Request], httpx2.Response]


@define(frozen=True, slots=True)
class ServiceSearch:
    """How one service answers a search."""

    provider: Callable[[Answer], BaseMatchingProvider]
    # The body with which the service says that it doesn't have the song.
    nothing: dict[str, object]
    # The status of a request that fails. A 400 is no failure where it is an answer.
    failure: int = 400


def http_client(answer: Answer) -> httpx2.AsyncClient:
    """A client whose requests the test answers."""
    return httpx2.AsyncClient(
        base_url="https://service.test", transport=httpx2.MockTransport(answer)
    )


def _apple(answer: Answer) -> AppleMusicMatchingProvider:
    client = AppleMusicAPIClient()
    client.cached_storefront = "us"
    client._client = http_client(answer)
    return AppleMusicMatchingProvider(client)


def _lastfm(answer: Answer) -> LastFMProvider:
    connector = LastFMConnector(api_key="key", api_secret="secret")
    connector._client._account = None
    connector._client._client = http_client(answer)
    return LastFMProvider(connector)


def _musicbrainz(answer: Answer) -> MusicBrainzProvider:
    connector = MusicBrainzConnector()
    connector._client._client = http_client(answer)
    return MusicBrainzProvider(connector)


def _spotify(answer: Answer) -> SpotifyProvider:
    connector = SpotifyConnector()
    connector._client._client = http_client(answer)
    return SpotifyProvider(connector)


def _tidal(answer: Answer) -> TidalMatchingProvider:
    client = TidalAPIClient()
    client._client = http_client(answer)
    return TidalMatchingProvider(client)


SERVICE_SEARCH: Final[Mapping[str, ServiceSearch]] = {
    "apple": ServiceSearch(_apple, {"data": []}),
    "lastfm": ServiceSearch(_lastfm, {"error": 6, "message": "Track not found"}),
    "musicbrainz": ServiceSearch(_musicbrainz, {"recordings": []}, failure=403),
    "spotify": ServiceSearch(_spotify, {"tracks": {"items": []}}),
    "tidal": ServiceSearch(_tidal, {"data": [], "links": {}}),
}
