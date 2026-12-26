"""Apple Music connector facade and registry entry.

Apple Music connects in-app via MusicKit JS (``browser_bridge`` — browser-
mediated, not OAuth): the SPA fetches the developer token from
``GET /api/v1/connectors/apple/musickit-config``, runs
``music.authorize()`` on the app page itself, and the resulting Music User
Token is stored by ``interface/api/routes/apple_auth.py``. There is no
redirect URL to build, so ``build_auth_url`` is ``None``.

``AppleMusicConnector`` is deliberately minimal — it holds the API client and
satisfies the registry's ``Closeable`` cleanup contract. Playlist/track
operations (and a ``BaseAPIConnector`` facade) land with the first importer
that consumes them; declaring them now would be interface without behavior.
"""

from attrs import define, field

from src.domain.entities.connector import PlayPolling
from src.infrastructure.connectors.apple.client import AppleMusicAPIClient
from src.infrastructure.connectors.protocols import ConnectorConfig


@define(slots=True)
class AppleMusicConnector:
    """Minimal Apple Music connector holding the API client.

    Exposes the client for direct use and implements ``aclose()`` so the
    registry / UoW cleanup path can release the pooled httpx2 client.
    """

    _client: AppleMusicAPIClient = field(
        init=False, factory=AppleMusicAPIClient, repr=False
    )

    @property
    def client(self) -> AppleMusicAPIClient:
        """Access to the underlying Apple Music API client."""
        return self._client

    async def aclose(self) -> None:
        """Close the underlying API client's HTTP connection pool."""
        await self._client.aclose()


def get_connector_config() -> ConnectorConfig:
    """Apple Music connector configuration."""
    from src.infrastructure.connectors.apple import factory as play_factory
    from src.infrastructure.connectors.apple.recently_played_importer import (
        FINGERPRINT_LENGTH,
    )

    return {
        "factory": AppleMusicConnector,
        # No metrics yet — enrichment is out of scope this cycle.
        "metrics": {},
        "display_name": "Apple Music",
        "category": "streaming",
        "auth_method": "browser_bridge",
        "capabilities": frozenset({"history_import_api"}),
        # In-app MusicKit connect — no redirect URL exists for this method.
        "build_auth_url": None,
        "play_importer_factories": {
            "incremental": play_factory.create_recently_played_importer
        },
        "import_options": frozenset({"force"}),
        "play_resolver_factory": play_factory.create_play_resolver,
        # When the last window isn't found again, one page is all that is stored.
        "play_polling": PlayPolling(window=FINGERPRINT_LENGTH, dated=False),
        "needs_isrc": True,
        "artist_url": lambda artist_id: f"https://music.apple.com/artist/{artist_id}",
        "album_url": lambda album: (
            f"https://music.apple.com/album/{album.connector_album_identifier}"
        ),
    }
