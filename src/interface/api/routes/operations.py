"""Operation status and SSE progress stream endpoints.

Provides real-time progress streaming via Server-Sent Events and
snapshot endpoints for querying operation state.
"""

import asyncio
from collections.abc import AsyncGenerator
import contextlib
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent

from src.application.runner import execute_use_case
from src.application.use_cases.get_operation_snapshot import (
    GetOperationSnapshotCommand,
    GetOperationSnapshotUseCase,
)
from src.application.workflows.engine.executor import shutdown_requested
from src.config import get_logger
from src.domain.entities.workflow import WorkflowRun
from src.domain.exceptions import NotFoundError
from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.operations import OperationSnapshotResponse
from src.interface.api.schemas.workflows import WorkflowRunNodeSchema
from src.interface.api.services.operation_stream import OperationStream
from src.interface.api.services.progress import get_operation_registry

logger = get_logger(__name__).bind(service="operations_api")

router = APIRouter(prefix="/operations", tags=["operations"])

# Server-side SSE keepalive interval. Beats Fly/Cloudflare proxy idle
# timeouts (~60s) and gives the client a "still alive" signal that's
# independent of workflow event emission cadence.
_SSE_KEEPALIVE_INTERVAL_SECONDS: Final = 15


async def _require_stream(
    operation_id: str, user_id: Annotated[str, Depends(get_current_user_id)]
) -> OperationStream:
    """Dependency: resolve the user's own operation stream before streaming.

    Runs before the generator starts, so a missing operation returns
    a proper 404 JSON error instead of opening an empty SSE stream. Another
    user's operation is missing too.
    """
    stream = await get_operation_registry().get_stream(operation_id)
    if stream is None or stream.user_id != user_id:
        raise NotFoundError(f"Operation {operation_id} not found")
    return stream


def _last_seq_received(request: Request) -> int:
    """The number in ``Last-Event-ID``, or 0 for a viewer that has nothing yet."""
    last_event_id = request.headers.get("Last-Event-ID", "")
    with contextlib.suppress(ValueError):
        return int(last_event_id.removeprefix("evt_"))
    return 0


@router.get("/{operation_id}/progress", response_class=EventSourceResponse)
async def stream_operation_progress(
    operation_id: str,
    stream: Annotated[OperationStream, Depends(_require_stream)],
    request: Request,
) -> AsyncGenerator[ServerSentEvent]:
    """Stream real-time progress for an operation via Server-Sent Events.

    Each viewer reads the whole stream from its own place: the start, or the
    frame after ``Last-Event-ID``.

    Uses FastAPI's built-in EventSourceResponse encoding which provides:
    - Automatic 15s keep-alive pings (prevents proxy timeouts)
    - Cache-Control: no-cache and X-Accel-Buffering: no headers
    - Proper SSE wire-format encoding including multi-line data handling
    """
    last_seq = _last_seq_received(request)

    while True:
        # Process-wide flag, set by the shutdown handler. Sits with the
        # disconnect check — both are per-iteration liveness, and both must be
        # reached even while events are arriving faster than the keepalive
        # timeout (a paged import easily does that). Leaving breaks a real
        # deadlock: uvicorn drains in-flight requests *before* running lifespan
        # shutdown, and it is the lifespan that ends the runs and so their streams —
        # a dashboard tab holding this stream open would keep the drain waiting on
        # a stream nobody ends. FastAPI's native EventSourceResponse is a bare
        # StreamingResponse marker with no shutdown handling of its own, so this
        # poll is the whole mechanism.
        if shutdown_requested():
            logger.info(
                "Closing SSE stream — shutdown requested",
                operation_id=operation_id,
            )
            break

        if await request.is_disconnected():
            logger.debug("SSE client disconnected", operation_id=operation_id)
            break

        try:
            frame = await asyncio.wait_for(
                stream.next_after(last_seq), timeout=_SSE_KEEPALIVE_INTERVAL_SECONDS
            )
        except TimeoutError:
            # Comment frame: keeps the connection alive without delivering
            # an event. EventSource clients ignore lines starting with ":".
            yield ServerSentEvent(comment="keepalive")
            continue

        if frame is None:
            break

        last_seq = frame.seq
        yield ServerSentEvent(data=frame.data, event=frame.event, id=frame.event_id)


@router.get("/{operation_id}/snapshot")
async def get_operation_snapshot(
    operation_id: str,
    user_id: str = Depends(get_current_user_id),
) -> OperationSnapshotResponse:
    """Persisted-state snapshot for an operation_id.

    Used by the frontend's watchdog (45 s without any SSE frame) to
    recover terminal state from the DB. Sweeper-marked-failed runs
    surface here even when the terminal SSE event was never delivered.

    404 if the operation_id has no matching run row, or if the calling
    user doesn't own the workflow that produced it. Authorization is
    enforced inside the use case via the workflow lookup.
    """
    command = GetOperationSnapshotCommand(user_id=user_id, operation_id=operation_id)
    result = await execute_use_case(
        lambda uow: GetOperationSnapshotUseCase().execute(command, uow),
        user_id=user_id,
    )
    return _to_snapshot(operation_id, result.run)


def _to_snapshot(operation_id: str, run: WorkflowRun) -> OperationSnapshotResponse:
    return OperationSnapshotResponse(
        id=run.id,
        workflow_id=run.workflow_id,
        run_number=run.run_number,
        status=run.status,
        definition_version=run.definition_version,
        started_at=run.started_at,
        completed_at=run.completed_at,
        heartbeat_at=run.heartbeat_at,
        duration_ms=run.duration_ms,
        output_track_count=run.output_track_count,
        output_playlist_id=run.output_playlist_id,
        error_message=run.error_message,
        created_at=run.created_at,
        operation_id=operation_id,
        nodes=[WorkflowRunNodeSchema.model_validate(n) for n in run.nodes],
    )
