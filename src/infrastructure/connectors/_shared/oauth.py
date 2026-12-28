"""Shared OAuth building blocks for connector auth modules.

The provider-agnostic pieces Spotify and Tidal both need: S256 PKCE
challenge computation (RFC 7636), the
answer to a refused refresh, the single-flight renewal of a sign-in, the
refresh carry-forward merge, the buffered expiry check, and the bearer-injection httpx2 auth flow with
its one-forced-refresh-then-replay 401 recovery. ``build_auth_url`` stays
per-connector — the authorize-request param dicts differ enough that a
shared assembler would hide what each provider actually sends.
"""

import asyncio
import base64
import collections.abc
from collections.abc import Awaitable, Callable
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import time
from typing import Final, Protocol, override
import urllib.parse
import webbrowser

import httpx2

from src.config import get_logger
from src.domain.exceptions import ConnectorAuthRequiredError, ConnectorInstanceError
from src.infrastructure.connectors._shared.connections import (
    service_label,
    sign_in_required,
)
from src.infrastructure.connectors._shared.http_client import parse_json_body
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    TokenStorage,
)

logger = get_logger(__name__).bind(service="connector_oauth")

# Whoever waits for another refresh must outlast its request.
_LOCK_TIMEOUT_HEADROOM_SECONDS: Final = 5.0

# The event loop alone would let a task go before it ends.
_renewals: set[asyncio.Task[StoredToken]] = set()


def compute_pkce_challenge(code_verifier: str) -> str:
    """Compute S256 PKCE code_challenge from a code_verifier (RFC 7636)."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


async def raise_for_refused_refresh(
    response: httpx2.Response,
    storage: TokenStorage,
    service: str,
    user_id: str,
    refresh_token: str,
) -> None:
    """Raise for a refused refresh, and mark a sign-in that is dead.

    ``invalid_grant`` can never succeed again: the user signs in once more.
    ``invalid_client`` refuses mixd's own credentials, and says nothing about the
    user's sign-in. Any other failure is the response's own ``HTTPStatusError``.
    """
    body = parse_json_body(response) if response.is_client_error else None
    match (body or {}).get("error"):
        case "invalid_grant":
            logger.warning("Refresh refused", connector=service)
            await storage.mark_rejected(service, user_id, refresh_token)
            raise sign_in_required(service)
        case "invalid_client":
            raise ConnectorInstanceError(service, label=service_label(service))
        case _:
            _ = response.raise_for_status()


async def renew_sign_in(
    storage: TokenStorage,
    service: str,
    user_id: str,
    current: StoredToken,
    refresh: Callable[[str, StoredToken], Awaitable[StoredToken]],
    *,
    request_timeout: float,
) -> StoredToken:
    """Renew ``current``, and give the sign-in that counts now.

    Of several refreshes at once, in any process, one asks the service, and the
    others take what it stored: a service can end the old refresh token, and would
    refuse the second. The stored sign-in counts, if the user has signed in again.
    One that has run out too is renewed once.

    A renewal that has begun runs to its commit, also when the caller is cancelled:
    the service may have ended the old refresh token by then, and the new one would
    be lost.

    ``refresh`` sends the refresh token of the sign-in that it gets, within
    ``request_timeout`` seconds. It raises ``ConnectorAuthRequiredError`` if the
    service refused it.

    Raises:
        ConnectorAuthRequiredError: The user has disconnected, or the service has
            refused the stored sign-in.
        TokenRefreshContendedError: Another refresh took too long.
    """
    renewal = asyncio.create_task(
        _renew(storage, service, user_id, current, refresh, request_timeout),
        name=f"renew_sign_in:{service}",
    )
    _renewals.add(renewal)
    renewal.add_done_callback(_renewal_ended)
    return await asyncio.shield(renewal)


def _renewal_ended(renewal: asyncio.Task[StoredToken]) -> None:
    """Let the task go, and read its error, which the caller may not wait for."""
    _renewals.discard(renewal)
    if not renewal.cancelled() and (error := renewal.exception()):
        # The text of a store's or a service's error can hold a token.
        error_type = type(error).__name__
        logger.info(
            "Sign-in not renewed", task=renewal.get_name(), error_type=error_type
        )


async def finish_renewals(timeout_seconds: float) -> None:
    """Let the renewals that are out reach their commit, before the process ends.

    For the server's shutdown, when nobody starts a new one any more. It returns at
    once when none is out.
    """
    if not _renewals:
        return
    logger.info("Waiting for sign-ins that are being renewed", count=len(_renewals))
    _, pending = await asyncio.wait(_renewals, timeout=timeout_seconds)
    if pending:
        logger.warning("Sign-ins not renewed before the stop", count=len(pending))


async def _renew(
    storage: TokenStorage,
    service: str,
    user_id: str,
    current: StoredToken,
    refresh: Callable[[str, StoredToken], Awaitable[StoredToken]],
    request_timeout: float,
) -> StoredToken:
    """The work of ``renew_sign_in``."""
    # The repository package imports this one.
    from src.infrastructure.persistence.repositories.token_refresh_lock import (
        single_flight_token_refresh,
    )

    async def renewed_once(
        refresh_token: str, sign_in: StoredToken
    ) -> StoredToken | None:
        """The result of this refresh or of another one. None: ask the store."""
        async with single_flight_token_refresh(
            service,
            user_id,
            current_refresh_token=refresh_token,
            lock_timeout_seconds=request_timeout + _LOCK_TIMEOUT_HEADROOM_SECONDS,
        ) as guard:
            if guard.rotated_token is not None:
                return guard.rotated_token
            renewed = await refresh(refresh_token, sign_in)
            return renewed if await guard.save(renewed) else None

    async def renewed_or_stored(sign_in: StoredToken) -> StoredToken:
        refresh_token = sign_in.get("refresh_token")
        if not refresh_token:
            raise sign_in_required(service)
        try:
            counts = await renewed_once(refresh_token, sign_in)
        except ConnectorAuthRequiredError:
            # The store tells whether it was the stored one that is dead.
            counts = None
        if counts is None:
            counts = await storage.load_token(service, user_id)
        if not counts or not counts.get("access_token"):
            raise sign_in_required(service, "reconnect" if counts else "not_connected")
        return counts

    sign_in = await renewed_or_stored(current)
    if token_expired(sign_in):
        sign_in = await renewed_or_stored(sign_in)
    return sign_in


def token_expired(token: StoredToken, buffer_seconds: int = 300) -> bool:
    """True if the token expires within ``buffer_seconds`` (default 300).

    The buffer gives headroom against provider clock skew or early
    invalidation — a token near expiry refreshes proactively instead of
    being spent on a request that would 401. A token without ``expires_at``
    reads as expired.
    """
    return int(time.time()) > token.get("expires_at", 0) - buffer_seconds


def carry_forward_token_fields(
    new: StoredToken,
    previous: StoredToken | None,
    *,
    refresh_token: str | None = None,
) -> StoredToken:
    """Merge refresh-omitted and mixd-owned fields into ``new``.

    Providers may omit ``refresh_token`` and ``scope`` from a refresh
    response even though the grant is intact — losing ``scope`` reads
    downstream as "the grant covers nothing", and losing ``refresh_token``
    stores a pair with no way to renew it. A present-but-empty value
    (``"refresh_token": null``) counts as omitted. ``refresh_token`` is the
    grant the caller just presented: it backstops the carry-forward when no
    ``previous`` token is loaded, so a refresh never persists a grant that
    cannot renew itself. ``extra_data`` and ``account_name`` are mixd's own
    fields (``authorized_at``, cached counts, the connector card's display
    name), never the provider's — they carry forward verbatim. Values present
    in ``new`` win, except ``extra_data``/``account_name``, which the provider
    never sends. Mutates and returns ``new``.
    """
    previous = previous or StoredToken()
    if not new.get("refresh_token"):
        if previous_refresh := previous.get("refresh_token"):
            new["refresh_token"] = previous_refresh
        elif refresh_token:
            new["refresh_token"] = refresh_token
    if not new.get("scope") and (previous_scope := previous.get("scope")):
        new["scope"] = previous_scope
    if (previous_extra := previous.get("extra_data")) is not None:
        new["extra_data"] = previous_extra
    if (previous_name := previous.get("account_name")) is not None:
        new["account_name"] = previous_name
    return new


class RefreshableTokenManager(Protocol):
    """What :class:`BearerAuth` needs from a connector's token manager."""

    async def get_valid_token(self) -> str:
        """Return a valid access token, refreshing proactively if needed."""
        ...

    async def force_refresh(self) -> str:
        """Force-refresh after a 401, returning the fresh access token."""
        ...


class BearerAuth(httpx2.Auth):
    """httpx2 async auth flow: injects Bearer token and retries once on 401.

    Used with a long-lived AsyncClient so token injection and the
    one-forced-refresh-then-replay are handled transparently without
    per-call boilerplate. Connectors subclass this with their own token
    manager type (``SpotifyBearerAuth``, ``TidalBearerAuth``).
    """

    _token_manager: RefreshableTokenManager

    def __init__(self, token_manager: RefreshableTokenManager) -> None:
        self._token_manager = token_manager

    @override
    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> collections.abc.AsyncGenerator[httpx2.Request, httpx2.Response]:
        token = await self._token_manager.get_valid_token()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request

        if response.status_code == HTTPStatus.UNAUTHORIZED:
            new_token = await self._token_manager.force_refresh()
            request.headers["Authorization"] = f"Bearer {new_token}"
            yield request


def capture_loopback_redirect(
    auth_url: str, port: int, *, service_label: str
) -> dict[str, str]:
    """Open the browser and capture one OAuth redirect on 127.0.0.1:port.

    A blocking one-shot ``HTTPServer`` that answers exactly one request (the
    callback) and returns the captured ``code`` and ``state``. The state check
    belongs to the caller, which knows what it sent.
    """
    captured: dict[str, str] = {}

    class _CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            captured["code"] = qs.get("code", [""])[0]
            captured["state"] = qs.get("state", [""])[0]
            self.send_response(HTTPStatus.OK)
            self.end_headers()
            _ = self.wfile.write(
                f"{service_label} authorization successful. "
                "You may close this tab.".encode()
            )

        @override
        def log_message(self, format: str, *args: object) -> None:
            pass  # Suppress HTTP server access logs

    server = HTTPServer(("127.0.0.1", port), _CallbackHandler)
    logger.info(f"Opening {service_label} authorization in browser...")
    _ = webbrowser.open(auth_url)
    server.handle_request()  # Block until exactly one request (the callback)
    server.server_close()
    return captured
