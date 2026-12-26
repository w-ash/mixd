"""Apple Music connector module.

Connectable via the MusicKit JS browser bridge (``auth_method
"browser_bridge"``): the per-user Music User Token is minted in the user's
browser by ``interface/api/routes/apple_auth.py`` and stored in token
storage; the API client rides the locally minted developer token on every
request.

Components:
- AppleMusicAPIClient: Pure API wrapper (developer-token bearer on every
  request, per-user Music-User-Token on /v1/me/* calls)
- AppleMusicConnector: Minimal facade holding the client (Closeable)
- DeveloperTokenProvider: Mints/caches the ES256 developer token JWT
- AppleMusicDeveloperAuth: httpx2 auth flow injecting the developer token
- AppleMusicErrorClassifier: JSON:API-aware error classification
- AppleMusicMatchingProvider: Conservative ISRC-only track matching
- AppleMusicInwardResolver: Catalog ids → library songs, by ISRC, then by name
- AppleMusicConnectorPlayResolver: connector_plays rows for service "apple"
- get_connector_config: Registry entry (``browser_bridge``)

Usage:
    from src.infrastructure.connectors.apple import AppleMusicAPIClient
    client = AppleMusicAPIClient()
    lookup = await client.get_songs_by_isrc("us", ["USUM72309818"])
"""

from src.infrastructure.connectors.apple.auth import (
    AppleMusicDeveloperAuth,
    DeveloperTokenProvider,
)
from src.infrastructure.connectors.apple.client import AppleMusicAPIClient
from src.infrastructure.connectors.apple.connector import (
    AppleMusicConnector,
    get_connector_config,
)
from src.infrastructure.connectors.apple.error_classifier import (
    AppleMusicErrorClassifier,
)
from src.infrastructure.connectors.apple.inward_resolver import (
    AppleMusicInwardResolver,
)
from src.infrastructure.connectors.apple.matching_provider import (
    AppleMusicMatchingProvider,
)
from src.infrastructure.connectors.apple.play_resolver import (
    AppleMusicConnectorPlayResolver,
)

__all__ = [
    "AppleMusicAPIClient",
    "AppleMusicConnector",
    "AppleMusicConnectorPlayResolver",
    "AppleMusicDeveloperAuth",
    "AppleMusicErrorClassifier",
    "AppleMusicInwardResolver",
    "AppleMusicMatchingProvider",
    "DeveloperTokenProvider",
    "get_connector_config",
]
