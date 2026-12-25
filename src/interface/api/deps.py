"""FastAPI dependencies for request-scoped values.

Provides dependency functions for extracting user identity and other
request-scoped context from the ASGI scope.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Literal, cast

from fastapi import Depends, Request

from src.application.chat.protocols import LLMClientProtocol
from src.application.use_cases._shared.sync_targets import (
    SYNC_TARGETS,
    SyncTarget,
    sync_target_service,
)
from src.config.constants import BusinessLimits
from src.domain.entities.connector import Connection
from src.domain.exceptions import (
    ChatUnavailableError,
)
from src.infrastructure.connectors._shared.connections import (
    load_connections,
    require_connection,
)
from src.interface.api.auth_gate import JWTClaims


def get_current_user_id(request: Request) -> str:
    """Extract the current user's ID from Neon Auth JWT claims.

    Reads the ``sub`` claim from ``scope["auth_user"]``, which is set by
    ``NeonAuthMiddleware`` when a valid JWT is present. Falls back to
    ``DEFAULT_USER_ID`` when auth is disabled (local dev) or claims are missing.

    Usage in route handlers (v0.6.2)::

        @router.get("/tracks")
        async def list_tracks(user_id: str = Depends(get_current_user_id)): ...
    """
    raw_claims = request.scope.get("auth_user")
    if isinstance(raw_claims, dict):
        claims = cast(JWTClaims, raw_claims)
        if sub := claims.get("sub"):
            return sub
    return BusinessLimits.DEFAULT_USER_ID


def require_sync_target_access(target_id: SyncTarget) -> Callable[..., Awaitable[None]]:
    """Build a pre-flight dependency that 409s unless ``target_id`` can run.

    The verdict is the one that ``sync_target_access`` gives the list endpoint, so
    a target can never advertise itself as runnable and then be refused at its own
    trigger route. The user gets an immediate, actionable error instead of a
    background operation that starts and then fails inside the importer.
    """
    service = sync_target_service(target_id)
    capability = SYNC_TARGETS[target_id].capability

    async def _dep(user_id: str = Depends(get_current_user_id)) -> None:
        _ = await require_connection(service, user_id, capability)

    return _dep


async def sync_target_access(
    user_id: str = Depends(get_current_user_id),
) -> Mapping[str, Connection]:
    """Verdict per sync target for this user, in one token read."""
    return await load_connections(
        {
            target: (sync_target_service(target), spec.capability)
            for target, spec in SYNC_TARGETS.items()
        },
        user_id,
    )


async def trigger_play_refresh(user_id: str = Depends(get_current_user_id)) -> None:
    """Kick off a play refresh for routes that read play data, without waiting.

    Attached via ``dependencies=[...]`` so handler signatures stay untouched.
    There is no single REST chokepoint for "reads plays" — the dashboard and the
    track detail are separate routes — so the dependency travels to each rather
    than the routes reaching for a service.

    Fire-and-forget: the response must never wait on a third-party API. The
    refresh lands for the *next* read, which is the right trade for a surface
    someone is actively browsing. Staleness gating and single-flight are the poll
    policy's job, so calling this on every request is cheap and idempotent —
    FastAPI also caches a dependency's result within one request, so attaching it
    twice costs nothing.
    """
    from src.application.services.play_freshness import spawn_ensure_fresh_plays

    spawn_ensure_fresh_plays(user_id, trigger_detail="web")


async def get_llm_client(user_id: str) -> LLMClientProtocol:
    """Resolve the acting user's chat LLM client (the injection seam tests override).

    Precedence (user key → server fallback → none) lives in one place —
    ``resolve_chat_credential``. When it yields nothing, raises
    ``ChatUnavailableError`` → 503 ``CHAT_UNAVAILABLE``. One user's key never
    resolves for another (RLS-scoped storage keyed by ``user_id``).
    """
    from src.infrastructure.chat.anthropic_adapter import get_anthropic_adapter_for_key
    from src.infrastructure.chat.credentials import resolve_chat_credential

    resolved = await resolve_chat_credential(user_id)
    if resolved is None:
        raise ChatUnavailableError(
            "The chat assistant is not configured. Add your Anthropic API key in "
            "Settings > Assistant."
        )
    return get_anthropic_adapter_for_key(resolved[0])


async def resolve_chat_source(user_id: str) -> Literal["user", "server"] | None:
    """Report which credential (if any) would serve this user's chat turn.

    Drives the per-user ``GET /assistant/status`` capability signal the frontend
    gate consumes. ``None`` means no assistant is available for this user.
    """
    from src.infrastructure.chat.credentials import resolve_chat_credential

    resolved = await resolve_chat_credential(user_id)
    return resolved[1] if resolved else None
