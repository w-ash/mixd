"""Spotify OAuth 2.0 token manager.

Implements the Authorization Code flow to obtain and refresh access tokens.
Token persistence is delegated to a TokenStorage implementation — either
file-based (CLI) or database-backed (hosted deployment).

Auth flow:
1. Check storage for a valid token — use it if not expired.
2. If token expired, POST to /api/token with refresh_token to get a new one.
3. If no token exists (first run), open browser to /authorize, run a minimal
   local HTTP server to capture the redirect code, then exchange code for tokens.

Thread safety: asyncio.Lock prevents concurrent token refresh storms when
multiple tasks call get_valid_token() simultaneously.
"""

import asyncio
import base64
from collections.abc import Mapping
from datetime import timedelta
import secrets
import time
from typing import TYPE_CHECKING, Final, NotRequired, TypedDict, cast
import urllib.parse

from attrs import define, field

from src.config import get_logger, settings
from src.domain.entities.connector import Capability
from src.domain.exceptions import ConnectorAuthRequiredError
from src.infrastructure.connectors._shared.connections import sign_in_required
from src.infrastructure.connectors._shared.http_client import (
    make_spotify_auth_client,
    parse_json_response,
)
from src.infrastructure.connectors._shared.oauth import (
    BearerAuth,
    capture_loopback_redirect,
    carry_forward_token_fields,
    compute_pkce_challenge,
    raise_for_refused_refresh,
    token_expired,
)
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    TokenStorage,
)
from src.infrastructure.connectors.protocols import CreateStateFn

if TYPE_CHECKING:
    # fastapi (~160ms import) is used only in annotations here; the guard
    # keeps it out of the CLI's connector import path.
    from fastapi import Request

logger = get_logger(__name__).bind(service="spotify_auth")

SPOTIFY_AUTHORIZE_URL = "https://accounts.spotify.com/authorize"

# A sign-in ends six months after the user gave it, and a refresh does not extend
# it. Refresh tokens expire then (policy of 2026-06-18).
SIGN_IN_LIFETIME: Final = timedelta(days=180)

_READ_LIBRARY: Final = frozenset({"user-library-read"})
_WRITE_PLAYLISTS: Final = frozenset({
    "playlist-modify-public",
    "playlist-modify-private",
})
CAPABILITY_SCOPES: Final[Mapping[Capability, frozenset[str]]] = {
    "history_import_api": frozenset({"user-read-recently-played"}),
    "likes_check": _READ_LIBRARY,
    "likes_import": _READ_LIBRARY,
    "playback": frozenset({
        "user-modify-playback-state",
        "user-read-currently-playing",
    }),
    "playlist_export": _WRITE_PLAYLISTS,
    "playlist_import": frozenset({
        "playlist-read-private",
        "playlist-read-collaborative",
    }),
    "playlist_sync": _WRITE_PLAYLISTS,
}
SPOTIFY_SCOPES: Final = sorted(frozenset[str]().union(*CAPABILITY_SCOPES.values()))


async def build_auth_url(
    user_id: str,
    request: Request,
    create_state: CreateStateFn,
) -> str:
    """Assemble Spotify's OAuth authorization URL with CSRF state + PKCE.

    Called from the generic ``/api/v1/connectors/{service}/auth-url`` route
    handler via the connector registry. ``create_state`` is injected so the
    server-side DB-backed state storage stays centralized — each connector
    only owns its provider-specific URL assembly.
    """
    del request  # Spotify's auth URL doesn't depend on the incoming request
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = compute_pkce_challenge(code_verifier)
    state = await create_state(user_id, "spotify", code_verifier=code_verifier)
    params = {
        "client_id": settings.credentials.spotify_client_id,
        "response_type": "code",
        "redirect_uri": settings.credentials.spotify_redirect_uri,
        "scope": " ".join(SPOTIFY_SCOPES),
        "state": state,
        "show_dialog": "true",
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
    }
    return f"{SPOTIFY_AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"


class SpotifyTokenCache(TypedDict):
    """Spotipy-compatible token cache format.

    All fields except ``extra_data`` are required because we normalize the raw
    Spotify API response before storing: _refresh_token() always preserves
    refresh_token and computes expires_at.

    ``extra_data["authorized_at"]`` (Unix ts) is stamped by ``exchange_code``
    and carried forward verbatim by ``_refresh_token`` — it anchors Spotify's
    6-month refresh-grant window, which counts from the original authorization
    and is not extended by refreshes. NotRequired: tokens stored before
    v0.11.2 lack it.

    ``account_name`` is mixd's cached display name (written by the connector
    status probe's ``/me`` backfill), never part of Spotify's token response —
    ``_refresh_token`` carries it forward so a silent refresh doesn't null it.
    """

    access_token: str
    token_type: str
    expires_in: int
    scope: str
    expires_at: int
    refresh_token: str
    account_name: NotRequired[str]
    extra_data: NotRequired[dict[str, object]]


# -------------------------------------------------------------------------
# TOKEN MANAGER
# -------------------------------------------------------------------------


@define(slots=True)
class SpotifyTokenManager:
    """Async OAuth 2.0 token manager for the Spotify Web API.

    Token persistence is delegated to the injected TokenStorage — file-based
    for CLI usage, database-backed for hosted deployment.

    Example:
        >>> from src.infrastructure.connectors._shared.token_storage import (
        ...     get_token_storage,
        ... )
        >>> mgr = SpotifyTokenManager(storage=get_token_storage())
        >>> token = await mgr.get_valid_token()
    """

    storage: TokenStorage
    user_id: str
    _refresh_lock: asyncio.Lock = field(factory=asyncio.Lock, init=False, repr=False)
    _token_info: SpotifyTokenCache | None = field(default=None, init=False, repr=False)

    # -------------------------------------------------------------------------
    # CACHE HELPERS
    # -------------------------------------------------------------------------

    async def _load_from_storage(self) -> SpotifyTokenCache | None:
        """Load token from storage. Returns None if missing."""
        stored = await self.storage.load_token("spotify", self.user_id)
        if stored is None:
            return None
        return cast(SpotifyTokenCache, stored)

    async def _keep_renewed(
        self, renewed: SpotifyTokenCache, refresh_token: str
    ) -> SpotifyTokenCache:
        """Store a renewed token, and give the one that counts now.

        That is the stored one, if the user has signed in again during the refresh.

        Raises:
            ConnectorAuthRequiredError: The user has disconnected during the refresh.
        """
        if await self.storage.renew_token(
            "spotify",
            self.user_id,
            cast(StoredToken, renewed),
            refreshed_with=refresh_token,
        ):
            return renewed
        self._token_info = None
        stored = await self._load_from_storage()
        if stored is None:
            raise sign_in_required("spotify", "not_connected")
        if not stored.get("access_token"):
            raise sign_in_required("spotify")
        return stored

    # -------------------------------------------------------------------------
    # OAUTH FLOWS
    # -------------------------------------------------------------------------

    def _basic_auth_header(self) -> str:
        """Return Base64-encoded Basic auth header value for client credentials."""
        client_id = settings.credentials.spotify_client_id
        client_secret = settings.credentials.spotify_client_secret.get_secret_value()
        return base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()

    async def _refresh_token(self, refresh_token: str) -> SpotifyTokenCache:
        """Exchange refresh token for new access token via /api/token.

        Raises:
            ConnectorAuthRequiredError: Spotify refused the sign-in, which is
                marked as dead. The user signs in again.
            ConnectorInstanceError: Spotify refused mixd's own credentials.
            httpx2.HTTPStatusError: On any other non-2xx response, unchanged.
        """
        async with make_spotify_auth_client() as client:
            response = await client.post(
                "/api/token",
                headers={"Authorization": f"Basic {self._basic_auth_header()}"},
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                },
            )
            try:
                await raise_for_refused_refresh(
                    response, self.storage, "spotify", self.user_id, refresh_token
                )
            except ConnectorAuthRequiredError:
                self._token_info = None
                raise
            raw = parse_json_response(response)

        expires_in = raw.get("expires_in", 3600)
        raw["expires_at"] = int(time.time()) + (
            expires_in if isinstance(expires_in, int) else 3600
        )
        # Spotify may omit refresh_token and scope from a refresh response, and
        # extra_data/account_name are ours (authorized_at anchors the 6-month
        # refresh-grant window; account_name is the status probe's /me
        # backfill) — carry all four forward from the cached token.
        merged = carry_forward_token_fields(
            cast("StoredToken", raw),
            cast("StoredToken | None", self._token_info),
            refresh_token=refresh_token,
        )
        logger.debug("Spotify access token refreshed successfully")
        return cast("SpotifyTokenCache", merged)

    def run_browser_auth(self) -> str:
        """Run Authorization Code flow: open browser, capture redirect code.

        Runs a minimal local HTTP server on port 8888 to capture the OAuth
        redirect callback. Blocks until the user authorizes or a request arrives.

        Returns:
            Authorization code from Spotify's redirect callback.

        Raises:
            RuntimeError: If authorization failed or no code was received.
        """
        client_id = settings.credentials.spotify_client_id
        redirect_uri = settings.credentials.spotify_redirect_uri
        state = secrets.token_urlsafe(16)

        params = {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": " ".join(SPOTIFY_SCOPES),
            "state": state,
        }
        auth_url = f"{SPOTIFY_AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"

        captured = capture_loopback_redirect(auth_url, 8888, service_label="Spotify")

        if not captured.get("code"):
            raise RuntimeError(
                "Spotify authorization failed — no authorization code received. Ensure the redirect URI is configured as http://127.0.0.1:8888/callback."
            )

        if captured.get("state") != state:
            raise RuntimeError(
                "Spotify authorization failed — OAuth state mismatch (possible CSRF)."
            )

        logger.debug("Spotify authorization code captured")
        return captured["code"]

    async def exchange_code(
        self, code: str, *, code_verifier: str | None = None
    ) -> SpotifyTokenCache:
        """Exchange authorization code for access + refresh tokens.

        When ``code_verifier`` is provided (PKCE flow), it's included in the
        token exchange so Spotify can verify the code_challenge sent during
        authorization. The CLI flow omits this — PKCE is optional for
        confidential clients that authenticate with a client_secret.
        """
        redirect_uri = settings.credentials.spotify_redirect_uri
        data: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        async with make_spotify_auth_client() as client:
            response = await client.post(
                "/api/token",
                headers={"Authorization": f"Basic {self._basic_auth_header()}"},
                data=data,
            )
            _ = response.raise_for_status()
            raw = parse_json_response(response)

        now = int(time.time())
        expires_in = raw.get("expires_in", 3600)
        raw["expires_at"] = now + (expires_in if isinstance(expires_in, int) else 3600)
        # Anchor of the 6-month refresh-grant window: this is the original
        # authorization moment, and refreshes carry it forward untouched.
        raw["extra_data"] = {"authorized_at": now}
        logger.info("Spotify authorization complete — token obtained")
        return cast(SpotifyTokenCache, raw)

    # -------------------------------------------------------------------------
    # PUBLIC API
    # -------------------------------------------------------------------------

    async def get_valid_token(self) -> str:
        """Return a valid Spotify access token, refreshing or re-authorizing as needed.

        Thread-safe: uses asyncio.Lock to prevent concurrent refresh storms.
        The second caller that arrives during a refresh will wait for the first
        to complete, then reuse the freshly-obtained token.

        Returns:
            Valid access token string.

        Raises:
            httpx2.HTTPStatusError: If token refresh request fails.
            ConnectorAuthRequiredError: If no working sign-in is stored. Server-safe: this
                method never launches the interactive browser flow, so it is
                callable from the FastAPI worker / per-request auth flow without
                blocking. Interactive connect runs ``run_browser_auth`` directly.
        """
        async with self._refresh_lock:
            # Load from storage on first call
            if self._token_info is None:
                self._token_info = await self._load_from_storage()

            # No token: refuse to launch browser OAuth here. This runs inside the
            # FastAPI worker and the per-API-request auth flow, where an
            # HTTPServer on 127.0.0.1:8888 would block forever and leak threads.
            # Interactive connect (CLI connect command / web OAuth callback)
            # calls run_browser_auth / exchange_code directly.
            if self._token_info is None:
                logger.info("No Spotify token found — auth required")
                raise sign_in_required("spotify", "not_connected")

            if token_expired(cast("StoredToken", self._token_info)):
                logger.debug("Spotify access token expired — refreshing")
                refresh_token = self._require_refresh_token(self._token_info)
                self._token_info = await self._keep_renewed(
                    await self._refresh_token(refresh_token), refresh_token
                )

            return self._token_info["access_token"]

    @staticmethod
    def _require_refresh_token(token_info: SpotifyTokenCache) -> str:
        """The refresh token. A sign-in that Spotify refused has none left."""
        refresh_token = token_info.get("refresh_token")
        if not refresh_token:
            raise sign_in_required("spotify")
        return refresh_token

    async def try_silent_refresh(self) -> SpotifyTokenCache | None:
        """Attempt silent token refresh without browser fallback.

        Unlike get_valid_token() which falls through to browser OAuth when no
        token exists, this method returns None on any failure — safe for
        server-side use where opening a browser would block the event loop.

        Returns refreshed token info on success, None on failure.

        Raises:
            ConnectorAuthRequiredError: The one failure that is NOT swallowed —
                the sign-in itself is dead.
        """
        async with self._refresh_lock:
            if self._token_info is None:
                self._token_info = await self._load_from_storage()
            if self._token_info is None:
                return None
            if not token_expired(cast("StoredToken", self._token_info)):
                return self._token_info
            refresh_token = self._require_refresh_token(self._token_info)
            try:
                renewed = await self._refresh_token(refresh_token)
            except ConnectorAuthRequiredError:
                raise
            except Exception:
                logger.warning("Silent token refresh failed", exc_info=True)
                return None
            self._token_info = await self._keep_renewed(renewed, refresh_token)
            return self._token_info

    async def force_refresh(self) -> str:
        """Force-refresh the access token regardless of its current expiry state.

        Call this after receiving a 401 Unauthorized response so the next
        get_valid_token() call returns a freshly-issued token.

        Returns:
            New valid access token string.

        Raises:
            httpx2.HTTPStatusError: If the refresh request fails.
            ConnectorAuthRequiredError: If the sign-in is dead or missing —
                propagated so in-flight API calls fail permanently instead of
                retrying it.
        """
        async with self._refresh_lock:
            if self._token_info is None:
                self._token_info = await self._load_from_storage()
            if self._token_info is None:
                raise sign_in_required("spotify", "not_connected")
            logger.debug("Force-refreshing Spotify access token after 401")
            refresh_token = self._require_refresh_token(self._token_info)
            self._token_info = await self._keep_renewed(
                await self._refresh_token(refresh_token), refresh_token
            )
            return self._token_info["access_token"]


# -------------------------------------------------------------------------
# HTTPX2 AUTH FLOW
# -------------------------------------------------------------------------


class SpotifyBearerAuth(BearerAuth):
    """Shared bearer-inject + one-401-retry flow over ``SpotifyTokenManager``."""
