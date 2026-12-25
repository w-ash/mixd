"""Spotify's stored sign-in, brought up to date, and profile identity fetch.

``refresh_sign_in`` silently refreshes an expired access token. ``fetch_spotify_profile`` is the best-effort
``GET /me`` identity fetch shared by the probe's backfill and the auth
callbacks (web + CLI).
"""

import asyncio
import time
from typing import cast

import httpx2

from src.config import get_logger
from src.domain.exceptions import ConnectorAuthRequiredError
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    TokenStorage,
)
from src.infrastructure.connectors.spotify.auth import SpotifyTokenManager

logger = get_logger(__name__).bind(service="connector_status")

SPOTIFY_ME_URL = "https://api.spotify.com/v1/me"
SPOTIFY_ME_TIMEOUT = 5.0

# Lazily built, module-lived client for GET /me probes — one TLS handshake and
# connection pool across status polls instead of one per call. Closed on API
# shutdown by aclose_profile_client() (the anthropic_adapter teardown pattern);
# a CLI process just lets it die with the process. The loop the client was
# built on is cached alongside it so a second in-process event loop never
# reuses a pool bound to a dead loop.
_profile_client: httpx2.AsyncClient | None = None
_profile_client_loop: asyncio.AbstractEventLoop | None = None


def _get_profile_client() -> httpx2.AsyncClient:
    """Return the pooled ``GET /me`` client, building it on first use.

    Rebuilds when the client is closed or was built on a different (now
    likely dead) event loop.
    """
    global _profile_client, _profile_client_loop
    loop = asyncio.get_running_loop()
    if (
        _profile_client is None
        or _profile_client.is_closed
        or _profile_client_loop is not loop
    ):
        # A client from another loop is dropped, not aclose()d — closing it
        # would await on its dead loop; GC reclaims the sockets.
        _profile_client = httpx2.AsyncClient(timeout=SPOTIFY_ME_TIMEOUT, verify=True)
        _profile_client_loop = loop
    return _profile_client


async def aclose_profile_client() -> None:
    """Close the pooled profile client — called on API shutdown."""
    global _profile_client, _profile_client_loop
    if _profile_client is not None:
        await _profile_client.aclose()
        _profile_client = None
        _profile_client_loop = None


async def fetch_spotify_profile(access_token: str) -> tuple[str | None, str | None]:
    """Best-effort fetch of Spotify identity via GET /me: (display_name, account_id).

    Uses the pooled module client — avoids heavy SpotifyAPIClient
    initialization, token manager, and retry policies. ``account_id`` is
    Spotify's designated key for external linkage (added 2026-05);
    development-mode payloads never carry ``email``/``country``/``product``
    (removed 2026-05), and older tokens may predate ``account_id`` entirely —
    both are tolerated as a missing field, never an error. Returns
    ``(None, None)`` on any failure.
    """
    try:
        resp = await _get_profile_client().get(
            SPOTIFY_ME_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        resp.raise_for_status()
        return _parse_me_profile(cast("dict[str, object]", resp.json()))
    except Exception:
        logger.debug("Failed to fetch Spotify profile", exc_info=True)
        return None, None


def _parse_me_profile(data: dict[str, object]) -> tuple[str | None, str | None]:
    """Pull ``(display_name, account_id)`` off a ``GET /me`` payload."""
    name = data.get("display_name") or data.get("id")
    account_id = data.get("account_id")
    return (
        str(name) if name else None,
        str(account_id) if account_id else None,
    )


def stamp_account_id(token: StoredToken, account_id: str | None) -> StoredToken:
    """Merge ``account_id`` into ``token``'s ``extra_data`` without disturbing
    other keys (e.g. ``authorized_at``). No-op (returns ``token`` unchanged)
    when ``account_id`` is falsy.
    """
    if not account_id:
        return token
    extra_data = {**(token.get("extra_data") or {}), "account_id": account_id}
    return cast("StoredToken", {**token, "extra_data": extra_data})


async def _backfill_profile(
    storage: TokenStorage,
    user_id: str,
    base_token: StoredToken,
    access_token: str,
) -> None:
    """Best-effort ``GET /me`` to fill a missing display name or account_id.

    Only fetches when the cache is actually incomplete — a token stored
    before v0.11.2 may have a cached name but no ``account_id``. Some tokens
    can NEVER yield one (older payload shapes): after a successful ``/me``
    that carries no ``account_id``, ``extra_data["account_id_unavailable"]``
    is stamped so later probes short-circuit instead of re-fetching and
    re-writing on every status poll (see the ``StoredToken`` contract). A
    fetch that fails outright stamps nothing — it taught us nothing, and the
    next probe simply tries again.

    Persists only the delta, through the narrow ``update_extra_data`` write
    (plus ``account_name`` when newly learned) — never a full-token upsert,
    which could write a refresh token loaded before a concurrent rotation
    back over the rotated grant. A save failure is swallowed (logged) rather
    than raised, mirroring the Apple storefront best-effort write-back:
    losing the persist just means the next probe tries again, it doesn't
    invalidate what this call learned.
    """
    extra_data = base_token.get("extra_data") or {}
    needs_name = not base_token.get("account_name")
    needs_account_id = not (
        extra_data.get("account_id") or extra_data.get("account_id_unavailable")
    )
    if not (needs_name or needs_account_id):
        return

    fetched_name, account_id = await fetch_spotify_profile(access_token)

    updates: dict[str, object] = {}
    if needs_account_id:
        if account_id:
            updates["account_id"] = account_id
        elif fetched_name is not None:
            # /me answered (a successful fetch always yields a name) but
            # carried no account_id — this token will never produce one.
            updates["account_id_unavailable"] = True
    new_name = fetched_name if needs_name else None
    if not updates and new_name is None:
        return
    try:
        await storage.update_extra_data(
            "spotify", user_id, updates, account_name=new_name
        )
    except Exception:
        logger.warning("Failed to persist Spotify profile backfill", exc_info=True)


async def refresh_sign_in(user_id: str, storage: TokenStorage) -> None:
    """Bring the stored sign-in up to date before the card shows it.

    An access token lives for an hour, so its card is the first to find out that
    Spotify has ended the sign-in: the refresh marks it. Also fills in the
    account's name and id where they are missing.
    """
    token = await storage.load_token("spotify", user_id)
    if token is None or not token.get("refresh_token"):
        return
    if (token.get("expires_at") or 0) <= time.time():
        manager = SpotifyTokenManager(storage=storage, user_id=user_id)
        try:
            refreshed = await manager.try_silent_refresh()
        except ConnectorAuthRequiredError:
            return
        if refreshed is None:
            return
        token = cast("StoredToken", refreshed)
    if access_token := token.get("access_token"):
        await _backfill_profile(storage, user_id, token, access_token)
