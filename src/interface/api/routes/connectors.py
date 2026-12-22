"""Connector status endpoints.

Thin route handler that delegates all token checking, refresh logic,
and status determination to the connector_status application service.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from src.application.runner import execute_use_case
from src.application.services.connector_playlist_sync_service import (
    forget_playlist_access,
)
from src.application.services.play_poll_policy import (
    get_play_polling_state,
    set_play_polling,
    stop_play_polling_after_disconnect,
)
from src.application.services.progress_broker import get_progress_broker
from src.application.use_cases.import_connector_playlist_as_canonical import (
    run_import_connector_playlists_as_canonical,
    to_operation_result,
)
from src.application.use_cases.list_connector_playlists import (
    ListConnectorPlaylistsCommand,
    ListConnectorPlaylistsUseCase,
)
from src.application.use_cases.sync_likes import get_all_checkpoint_statuses
from src.domain.entities.connector import (
    CREDENTIAL_AUTH_METHODS,
    Capability,
    derive_status_state,
)
from src.domain.entities.playlist_link import SyncDirection
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.infrastructure.connectors._shared.connector_status import (
    get_all_connector_statuses,
)
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.connectors.protocols import ConnectorConfig
from src.interface.api.deps import get_current_user_id
from src.interface.api.rate_limit import InMemoryRateLimiter
from src.interface.api.schemas.connectors import (
    ConnectorMetadataSchema,
    ConnectorPlaylistBrowseResponse,
    ConnectorPlaylistBrowseSchema,
    ConnectorTokenRequest,
    ImportConnectorPlaylistsRequest,
    PlayPollingRequest,
    PlayPollingResponse,
)
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.services.progress import OperationBoundEmitter
from src.interface.api.services.sse_operations import launch_sse_operation

router = APIRouter(prefix="/connectors", tags=["connectors"])

# The token-connect path runs the connector's live validation probe, which
# makes it a validation oracle (submit-and-observe) and spends that provider's
# instance-wide budget. A tight window keyed on service + user throttles it
# without impeding legitimate use, and without one connector's attempts
# exhausting another's — mirrors the assistant key-probe limiter
# (routes/assistant.py).
_token_limiter = InMemoryRateLimiter(
    max_requests=5,
    window_seconds=60,
    message="Too many token attempts. Please wait a minute and try again.",
)


def _require_connector(
    service: str, *, capability: Capability | None = None
) -> ConnectorConfig:
    """Resolve a service name to its registered config, raising HTTP errors on mismatch.

    Raises 404 if the connector is unknown, 501 if a required capability is
    declared as missing. Returns the resolved config so callers can read
    ``auth_method`` and ``capabilities`` without a second registry lookup.
    """
    config = discover_connectors().get(service)
    if config is None:
        raise HTTPException(status_code=404, detail=f"Unknown connector: {service}")
    if capability is not None and capability not in config["capabilities"]:
        raise HTTPException(
            status_code=501,
            detail=f"{service} does not support '{capability}'",
        )
    return config


@router.get("")
async def get_connectors(
    user_id: str = Depends(get_current_user_id),
) -> list[ConnectorMetadataSchema]:
    """Return rich metadata for every registered connector.

    Merges static registry data (display_name, category, capabilities,
    auth_method) with the live status probe (connected, account_name,
    token_expires_at, auth_error), freshness data from ``DBSyncCheckpoint``
    (last_synced_at), and derives the UI-facing ``status`` enum.
    """
    registry = discover_connectors()
    # Probes hit TokenStorage; checkpoint fetch hits the UoW-managed session.
    # Independent DB paths — run concurrently.
    async with asyncio.TaskGroup() as tg:
        statuses_task = tg.create_task(get_all_connector_statuses(user_id))
        last_synced_task = tg.create_task(_last_synced_by_service(user_id))
    by_name = {s.name: s for s in statuses_task.result()}
    last_synced = last_synced_task.result()

    return [
        ConnectorMetadataSchema(
            name=name,
            display_name=config["display_name"],
            category=config["category"],
            auth_method=config["auth_method"],
            status=derive_status_state(by_name[name]),
            connected=by_name[name].connected,
            account_name=by_name[name].account_name,
            token_expires_at=by_name[name].token_expires_at,
            auth_error=by_name[name].auth_error,
            last_synced_at=last_synced.get(name),
            detail=by_name[name].detail,
            capabilities=sorted(config["capabilities"]),
        )
        for name, config in registry.items()
    ]


async def _last_synced_by_service(user_id: str) -> dict[str, datetime]:
    """Return the most recent ``last_sync_timestamp`` per service for a user.

    Reuses the existing ``get_all_checkpoint_statuses`` use case (also powers
    the imports + CLI history status views), keeping the "how do we know
    when a user last synced" logic in one place.
    """
    statuses = await get_all_checkpoint_statuses(user_id=user_id)
    latest: dict[str, datetime] = {}
    for s in statuses:
        if s.last_sync_timestamp is None:
            continue
        existing = latest.get(s.service)
        if existing is None or s.last_sync_timestamp > existing:
            latest[s.service] = s.last_sync_timestamp
    return latest


def _require_token_validator(
    service: str,
) -> Callable[[str], Awaitable[StoredToken]]:
    """Resolve a connector's live BYO-token validator, or 400.

    Declaring ``validate_token`` is what makes a ``token`` connector reachable
    here: an OAuth or browser-bridge connector has no pasted secret to prove,
    so it is rejected before any storage is touched.
    """
    config = _require_connector(service)
    validate = config.get("validate_token")
    if config["auth_method"] != "token" or validate is None:
        raise HTTPException(
            status_code=400, detail=f"{service} does not accept a pasted token"
        )
    return validate


@router.put("/{service}/token", status_code=204)
async def put_connector_token(
    service: str,
    body: ConnectorTokenRequest,
    user_id: str = Depends(get_current_user_id),
) -> None:
    """Validate and store a user's BYO personal access token for a connector.

    The v0.6.5 credential carve-out shape (like the assistant BYO-key): the
    token is proved live by the connector's own ``validate_token`` hook — which
    also caches whatever its status probe renders — then stored encrypted.
    Write-only: never returned by any endpoint. A rejected token raises the
    connector's own invalid-token error, which the middleware maps to a 400
    envelope (the shape the token form reads); disconnect is the generic
    ``DELETE /connectors/{service}/token``.
    """
    validate = _require_token_validator(service)
    _token_limiter.check(f"{service}:{user_id}")
    stored = await validate(body.token.strip())
    await get_token_storage().save_token(service, user_id, stored)


@router.delete("/{service}/token", status_code=204)
async def delete_connector_token(
    service: str,
    user_id: str = Depends(get_current_user_id),
) -> None:
    """Remove a connector's stored credential, disconnecting it.

    Only connectors that store a per-user credential
    (``CREDENTIAL_AUTH_METHODS``) can be disconnected; anything else
    (public APIs, coming-soon stubs) returns 400. Cleanup is config-driven:
    the connector's ``on_disconnect`` hook runs when declared, and a polled
    play channel (``supports_play_polling``) gets its heartbeat stopped here
    because that teardown is application-owned — connector configs cannot
    reference it.
    """
    config = _require_connector(service)
    if config["auth_method"] not in CREDENTIAL_AUTH_METHODS:
        raise HTTPException(status_code=400, detail=f"Cannot disconnect {service}")
    await forget_playlist_access(service, user_id=user_id)
    await get_token_storage().delete_token(service, user_id)
    if (on_disconnect := config.get("on_disconnect")) is not None:
        await on_disconnect(user_id)
    if config.get("supports_play_polling", False):
        # Without this the poller keeps firing against a token that no longer
        # exists — harmless (every tick vetoes) but it clutters the run log.
        await stop_play_polling_after_disconnect(user_id)


def _require_play_polling(service: str) -> None:
    """Gate the play-polling routes on config declarations, not service names.

    Capability alone is not enough: Apple Music declares ``history_import_api``
    but the poll policy still targets ``spotify:plays`` (see the "Generalize
    adaptive play polling" backlog note), so the routes also require
    ``supports_play_polling`` — a service enables polling by declaring the
    flag in its own package once the policy covers it.
    """
    config = _require_connector(service, capability="history_import_api")
    if not config.get("supports_play_polling", False):
        raise HTTPException(
            status_code=400, detail=f"{service} does not support play polling"
        )


@router.put("/{service}/play-polling")
async def set_connector_play_polling(
    service: str,
    body: PlayPollingRequest,
    user_id: str = Depends(get_current_user_id),
) -> PlayPollingResponse:
    """Turn adaptive play polling on or off for a connector.

    Separate from the schedule routes on purpose: this target's cadence is
    self-managed, so it is deliberately excluded from ``USER_SCHEDULABLE_TARGETS``
    and its upsert route 400s. What a user *can* decide is whether it runs, and
    that needs a surface — enabling otherwise happens only inside the OAuth
    callback, stranding anyone who consented before the feature shipped.
    """
    _require_play_polling(service)
    state = await set_play_polling(user_id, enabled=body.enabled)
    return PlayPollingResponse(
        enabled=state.enabled,
        interval_minutes=state.interval_minutes,
        next_run_at=state.next_run_at,
    )


@router.get("/{service}/play-polling")
async def get_connector_play_polling(
    service: str,
    user_id: str = Depends(get_current_user_id),
) -> PlayPollingResponse:
    """Current polling state — off, or on with its live backed-off cadence."""
    _require_play_polling(service)
    state = await get_play_polling_state(user_id)
    return PlayPollingResponse(
        enabled=state.enabled,
        interval_minutes=state.interval_minutes,
        next_run_at=state.next_run_at,
    )


@router.get("/{service}/playlists")
async def list_connector_playlists(
    service: str,
    user_id: str = Depends(get_current_user_id),
    force_refresh: bool = Query(
        default=False,
        description="Bypass the DBConnectorPlaylist cache and re-fetch from the connector",
    ),
) -> ConnectorPlaylistBrowseResponse:
    """List the user's playlists on the given connector for the browser dialog.

    Shows only the playlists that the user's own account has returned. Reads
    them from the cache once the account has been listed; ``force_refresh``, or
    a first visit, lists the account again. Per-playlist ``import_status``
    reflects whether this user has already linked the connector playlist into
    Mixd. Connectors that don't declare ``playlist_import`` in their capabilities
    return 501.
    """
    _require_connector(service, capability="playlist_import")
    command = ListConnectorPlaylistsCommand(
        user_id=user_id, connector_name=service, force_refresh=force_refresh
    )
    result = await execute_use_case(
        lambda uow: ListConnectorPlaylistsUseCase().execute(command, uow),
        user_id=user_id,
    )
    return ConnectorPlaylistBrowseResponse(
        data=[
            ConnectorPlaylistBrowseSchema.model_validate(p) for p in result.playlists
        ],
        from_cache=result.from_cache,
        fetched_at=result.fetched_at,
    )


@router.post("/{service}/playlists/import", status_code=202)
async def import_connector_playlists(
    service: str,
    body: ImportConnectorPlaylistsRequest,
    user_id: str = Depends(get_current_user_id),
) -> OperationStartedResponse:
    """Kick off an async connector-playlist import tracked via SSE.

    Non-atomic: one failing playlist doesn't abort the others. Each
    successful import creates a canonical ``Playlist`` + ``PlaylistLink``;
    previously-imported playlists with a known snapshot are short-circuited
    into ``skipped_unchanged``. Per-playlist progress (including intra-
    playlist track pagination for large playlists) streams as sub-operation
    events on ``GET /api/v1/operations/{operation_id}/progress``.
    """
    _require_connector(service, capability="playlist_import")

    async def _import(emitter: OperationBoundEmitter) -> object:
        result = await run_import_connector_playlists_as_canonical(
            user_id=user_id,
            connector_name=service,
            connector_playlist_identifiers=[
                ConnectorPlaylistIdentifier(x)
                for x in body.connector_playlist_identifiers
            ],
            sync_direction=SyncDirection(body.sync_direction),
            progress_emitter=emitter,
            progress_broker=get_progress_broker(),
            # The request op (owned by run_sse_operation) is the top op; per-playlist
            # sub-ops parent to it directly so the single-level subscriber routes them.
            parent_operation_id=emitter.operation_id,
            run_id=emitter.run_id,
        )
        # Return an OperationResult so the SSE seam records real status + counts
        # on the audit row + terminal event (the durability fix).
        return to_operation_result(result)

    return await launch_sse_operation(
        user_id=user_id,
        operation_type="import_connector_playlists",
        coro_factory=_import,
        # Persist how to re-invoke this import so "Retry failed only" can rebuild
        # the call from the run alone (failed ids come from the audit issues).
        # Connector config strings only — never ids or user_id.
        request_params={
            "connector_name": service,
            "sync_direction": body.sync_direction,
        },
    )
