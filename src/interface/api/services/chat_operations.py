"""Interface-layer ``OperationLauncher`` for confirmed long-running chat tools.

Epic 3's five long tools (``run_workflow``, ``import_connector_playlists``,
``apply_playlist_assignments``, ``sync_playlist_link``, ``import_data``) carry no
application executor: launching a background SSE operation needs the operation
registry, progress broker, and background dispatch, all of which live in the
interface layer. So the application registry calls this launcher on confirmation
(``execute_confirmed_action(..., operation_launcher=launch_chat_operation)``); it
maps the claimed action's ``tool_name`` + ``details`` (stored by
``application/chat/dispatchers/long_ops.py``) to the *same* interface launcher
the matching REST route uses, and returns the ``{operation_id, run_id}`` handle
the chat panel subscribes to over ``GET /operations/{id}/progress``.

The returned envelope is intentionally uniform across all five tools —
``{"status": "operation_started", "operation_id", "run_id", "description"}`` — so
the frontend ``ToolResultCard`` can dispatch a progress card on
``summary.status == "operation_started"`` regardless of which tool launched.
"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol
from uuid import UUID

from src.application.chat.pending_actions import PendingAction
from src.application.services.progress_broker import get_progress_broker
from src.application.use_cases.apply_playlist_assignments import (
    apply_to_operation_result,
    run_apply_playlist_assignments,
)
from src.application.use_cases.import_connector_playlist_as_canonical import (
    run_import_connector_playlists_as_canonical,
    to_operation_result,
)
from src.application.use_cases.import_play_history import ImportMode, run_import
from src.application.use_cases.rebuild_play_history import run_rebuild
from src.application.use_cases.sync_likes import run_likes_import
from src.domain.entities.playlist import SPOTIFY_CONNECTOR
from src.domain.entities.playlist_link import SyncDirection
from src.domain.entities.shared import ConnectorPlaylistIdentifier, JsonDict
from src.domain.exceptions import ToolExecutionError
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.services.album_enrichment import launch_album_enrichment
from src.interface.api.services.artist_enrichment import launch_artist_enrichment
from src.interface.api.services.artist_minting import launch_artist_minting
from src.interface.api.services.playlist_sync import launch_playlist_link_sync
from src.interface.api.services.progress import OperationBoundEmitter
from src.interface.api.services.sse_operations import launch_sse_operation
from src.interface.api.services.workflow_execution import launch_workflow_run

# One launcher: reads the confirmed action's details, kicks off the background
# operation, and returns the ``(operation_id, run_id)`` handle for the envelope.
type _LaunchFn = Callable[[JsonDict, str], Awaitable[tuple[str, str | None]]]


# --- details narrowing (details were validated by long_ops.py at propose time,
# but JsonValue still needs narrowing to concrete types for the launcher calls) -


def _require_str(details: JsonDict, key: str) -> str:
    value = details.get(key)
    if not isinstance(value, str) or not value:
        raise ToolExecutionError(f"Missing '{key}' in confirmed action details")
    return value


def _opt_str(details: JsonDict, key: str) -> str | None:
    value = details.get(key)
    return value if isinstance(value, str) and value else None


def _str_list(details: JsonDict, key: str) -> list[str]:
    raw = details.get(key)
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        raise ToolExecutionError(f"'{key}' in confirmed action details must be a list")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ToolExecutionError(f"'{key}' must contain only strings")
        out.append(item)
    return out


def _opt_int(details: JsonDict, key: str) -> int | None:
    value = details.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _flag(details: JsonDict, key: str) -> bool:
    return details.get(key) is True


# --- per-tool launchers (each mirrors its REST route's wiring) --------------


async def _launch_run_workflow(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``POST /workflows/{id}/run`` (``launch_workflow_run``)."""

    workflow_id = UUID(_require_str(details, "workflow_id"))
    resp = await launch_workflow_run(workflow_id, user_id)
    return resp.operation_id, str(resp.run_id)


async def _launch_sync_playlist_link(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``POST /playlists/{id}/links/{link_id}/sync`` (``launch_playlist_link_sync``).

    Threads ``confirm_token`` + ``direction_override`` so a destructive sync
    whose token is stale/missing still raises ``ConfirmationRequiredError`` here.
    """

    link_id = UUID(_require_str(details, "link_id"))
    resp = await launch_playlist_link_sync(
        link_id=link_id,
        user_id=user_id,
        direction_override=_opt_str(details, "direction_override"),
        confirm_token=_opt_str(details, "confirm_token"),
        initiated_by="assistant",
    )
    return resp.operation_id, resp.run_id


async def _launch_import_connector_playlists(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``POST /connectors/{service}/playlists/import``."""
    connector_name = _require_str(details, "connector_name")
    identifiers = [
        ConnectorPlaylistIdentifier(x) for x in _str_list(details, "identifiers")
    ]
    sync_direction = SyncDirection(_opt_str(details, "sync_direction") or "pull")
    force = _flag(details, "force")

    async def _import(emitter: OperationBoundEmitter) -> object:
        result = await run_import_connector_playlists_as_canonical(
            user_id=user_id,
            connector_name=connector_name,
            connector_playlist_identifiers=identifiers,
            sync_direction=sync_direction,
            force=force,
            progress_emitter=emitter,
            progress_broker=get_progress_broker(),
            parent_operation_id=emitter.operation_id,
            run_id=emitter.run_id,
        )
        return to_operation_result(result)

    resp = await launch_sse_operation(
        user_id=user_id,
        operation_type="import_connector_playlists",
        coro_factory=_import,
        initiated_by="assistant",
        request_params={
            "connector_name": connector_name,
            "sync_direction": sync_direction.value,
        },
    )
    return resp.operation_id, resp.run_id


async def _launch_apply_playlist_assignments(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``POST /playlist-assignments/apply-bulk``."""
    connector_name = _opt_str(details, "connector_name") or SPOTIFY_CONNECTOR
    raw_ids = details.get("assignment_ids")
    assignment_ids = (
        [UUID(x) for x in _str_list(details, "assignment_ids")]
        if raw_ids is not None
        else None
    )

    async def _apply(emitter: OperationBoundEmitter) -> object:
        return apply_to_operation_result(
            await run_apply_playlist_assignments(
                user_id=user_id,
                connector_name=connector_name,
                assignment_ids=assignment_ids,
                progress_emitter=emitter,
            )
        )

    resp = await launch_sse_operation(
        user_id=user_id,
        operation_type="apply_assignments_bulk",
        coro_factory=_apply,
        name_prefix="apply_bulk",
        initiated_by="assistant",
    )
    return resp.operation_id, resp.run_id


async def _launch_import_data(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror the ``POST /imports/*`` routes reachable from chat.

    The Spotify GDPR-export import stays out: its REST route ingests an uploaded
    file the chat channel can't provide, so it never reaches the enum and
    ``import_data``'s propose-time ``require_choice`` rejects it before an action
    is stored. The recently-played API import (v0.10.1) needs no file and is
    offered as ``spotify_recent``.
    """
    source = _require_str(details, "source")
    limit = _opt_int(details, "limit")
    force = _flag(details, "force")

    if source == "lastfm_history":
        # ``force`` = re-import from the beginning (full) vs resume a checkpoint
        # (incremental) — the same semantics the details contract documents.
        mode: ImportMode = "full" if force else "incremental"
        username = _opt_str(details, "username")

        async def _lastfm(emitter: OperationBoundEmitter) -> object:
            return await run_import(
                user_id=user_id,
                service="lastfm",
                mode=mode,
                limit=limit,
                username=username,
                progress_emitter=emitter,
            )

        resp = await launch_sse_operation(
            user_id=user_id,
            operation_type="import_lastfm_history",
            coro_factory=_lastfm,
            initiated_by="assistant",
        )
        return resp.operation_id, resp.run_id

    if source == "spotify_likes":

        async def _likes(emitter: OperationBoundEmitter) -> object:
            return await run_likes_import(
                user_id=user_id,
                connector="spotify",
                limit=limit,
                force=force,
                progress_emitter=emitter,
            )

        resp = await launch_sse_operation(
            user_id=user_id,
            operation_type="import_spotify_likes",
            coro_factory=_likes,
            initiated_by="assistant",
        )
        return resp.operation_id, resp.run_id

    if source == "spotify_recent":

        async def _recent(emitter: OperationBoundEmitter) -> object:
            # ``force`` = ignore the stored poll cursor and re-read the whole
            # retained window. Dropping it here would let the model promise a
            # from-scratch re-import on the confirmation card and then quietly
            # resume, which is the one behaviour the card must not lie about.
            return await run_import(
                user_id=user_id,
                service="spotify",
                mode="recent",
                limit=limit,
                progress_emitter=emitter,
                force=force,
            )

        resp = await launch_sse_operation(
            user_id=user_id,
            operation_type="import_spotify_recent",
            coro_factory=_recent,
            initiated_by="assistant",
        )
        return resp.operation_id, resp.run_id

    # Unreachable in practice — the propose-time enum admits only the sources
    # above — but kept as a loud guard against a future misclassified spec.
    raise ToolExecutionError(f"Unknown import source: {source}")


async def _launch_rebuild_play_history(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``mixd plays rebuild`` — full-history ledger projection."""
    dry_run = _flag(details, "dry_run")

    async def _rebuild(emitter: OperationBoundEmitter) -> object:
        # Unwrap to the OperationResult — launch_sse_operation's audit path
        # type-matches OperationResult to record counts; the wrapper would
        # fall through to a bare "complete" with no stats.
        rebuild_result = await run_rebuild(
            user_id=user_id, dry_run=dry_run, progress_emitter=emitter
        )
        return rebuild_result.result

    resp = await launch_sse_operation(
        user_id=user_id,
        operation_type="rebuild_play_history",
        coro_factory=_rebuild,
        initiated_by="assistant",
    )
    return resp.operation_id, resp.run_id


class _EnrichmentLauncher(Protocol):
    """``launch_artist_enrichment`` and ``launch_album_enrichment``."""

    def __call__(
        self,
        *,
        user_id: str,
        limit: int | None,
        refresh_older_than_days: int,
        initiated_by: str,
    ) -> Awaitable[OperationStartedResponse]: ...


async def _launch_enrichment(
    launch: _EnrichmentLauncher, details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    refresh_days = _opt_int(details, "refresh_older_than_days")
    resp = await launch(
        user_id=user_id,
        limit=_opt_int(details, "limit"),
        refresh_older_than_days=30 if refresh_days is None else refresh_days,
        initiated_by="assistant",
    )
    return resp.operation_id, resp.run_id


async def _launch_enrich_artists(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``mixd artists enrich`` — MusicBrainz identity resolution."""
    return await _launch_enrichment(launch_artist_enrichment, details, user_id)


async def _launch_enrich_albums(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``mixd albums enrich`` — identity, covers and track order."""
    return await _launch_enrichment(launch_album_enrichment, details, user_id)


async def _launch_mint_artists(
    details: JsonDict, user_id: str
) -> tuple[str, str | None]:
    """Mirror ``mixd artists mint`` — canonical artists from the stored credits."""
    raw_limit = details.get("limit")
    limit = int(raw_limit) if isinstance(raw_limit, int) else None

    resp = await launch_artist_minting(
        user_id=user_id,
        limit=limit,
        dry_run=bool(details.get("dry_run", False)),
        initiated_by="assistant",
    )
    return resp.operation_id, resp.run_id


_LAUNCHERS: dict[str, _LaunchFn] = {
    "run_workflow": _launch_run_workflow,
    "sync_playlist_link": _launch_sync_playlist_link,
    "import_connector_playlists": _launch_import_connector_playlists,
    "apply_playlist_assignments": _launch_apply_playlist_assignments,
    "import_data": _launch_import_data,
    "rebuild_play_history": _launch_rebuild_play_history,
    "enrich_albums": _launch_enrich_albums,
    "enrich_artists": _launch_enrich_artists,
    "mint_artists": _launch_mint_artists,
}


async def launch_chat_operation(action: PendingAction, user_id: str) -> JsonDict:
    """Launch the background operation a confirmed long-running chat action names.

    Implements ``application.chat.protocols.OperationLauncher``. Injected into
    ``execute_confirmed_action`` by the FastAPI chat route; unknown ``tool_name``
    raises so a misclassified spec fails loudly rather than silently no-op'ing.
    """
    launcher = _LAUNCHERS.get(action.tool_name)
    if launcher is None:
        raise ToolExecutionError(
            f"'{action.tool_name}' is not a launchable chat operation"
        )
    operation_id, run_id = await launcher(action.details, user_id)
    return {
        "status": "operation_started",
        "operation_id": operation_id,
        "run_id": run_id,
        "description": action.description,
    }
