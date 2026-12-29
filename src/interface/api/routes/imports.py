"""Import of uploaded play files, and the checkpoint of every sync target."""

from fastapi import APIRouter, Depends, HTTPException, UploadFile

from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.imports import (
    CheckpointStatusSchema,
    ImportQueueEntrySchema,
    ImportQueueResponse,
    ImportQueueSchema,
)
from src.interface.api.services.import_queue import (
    ImportQueue,
    cancel_pending,
    get_queue,
    receive_export_upload,
)

router = APIRouter(prefix="/imports", tags=["imports"])


def _queue_schema(queue: ImportQueue) -> ImportQueueSchema:
    """Wire form of a queue that exists."""
    return ImportQueueSchema(
        queue_id=queue.queue_id,
        operation_id=queue.operation_id,
        started_at=queue.started_at,
        entries=[
            ImportQueueEntrySchema.model_validate(e, from_attributes=True)
            for e in queue.entries
        ],
    )


@router.post("/spotify/history")
async def import_spotify_history(
    files: list[UploadFile],
    user_id: str = Depends(get_current_user_id),
) -> ImportQueueSchema:
    """Queue Spotify GDPR export JSON files for one sequential, unattended import.

    A single file is the degenerate one-entry queue. Guards, capped streaming,
    and queue start all live in ``receive_export_upload`` (409/422/413).
    """
    queue = await receive_export_upload(user_id, files)
    return _queue_schema(queue)


@router.get("/spotify/history/queue")
async def get_spotify_history_queue(
    user_id: str = Depends(get_current_user_id),
) -> ImportQueueResponse:
    """The user's current import queue, so a reloaded tab re-attaches to it.

    Always 200: "no import is running" is an answer, and the client renders it
    as the idle state rather than as a failed request.
    """
    queue = get_queue(user_id)
    return ImportQueueResponse(queue=_queue_schema(queue) if queue else None)


@router.delete("/spotify/history/queue")
async def cancel_spotify_history_queue(
    user_id: str = Depends(get_current_user_id),
) -> ImportQueueSchema:
    """Cancel the queue's not-yet-started entries; the running one finishes."""
    queue = cancel_pending(user_id)
    if queue is None:
        raise HTTPException(status_code=404, detail="No import queue")
    return _queue_schema(queue)


# ---------------------------------------------------------------------------
# Checkpoint status
# ---------------------------------------------------------------------------


@router.get("/checkpoints")
async def get_checkpoints(
    user_id: str = Depends(get_current_user_id),
) -> list[CheckpointStatusSchema]:
    """Get how far each sync target got."""
    from src.application.use_cases.sync_checkpoints import (
        get_sync_checkpoint_statuses,
    )

    statuses = await get_sync_checkpoint_statuses(user_id)
    return [
        CheckpointStatusSchema(
            target=s.target,
            last_sync_timestamp=s.last_sync_timestamp,
            has_previous_sync=s.has_previous_sync,
            local_count=s.local_count,
            remote_total=s.remote_total,
            unsent_count=s.unsent_count,
            to_take_back_count=s.to_take_back_count,
            last_polled_at=s.last_polled_at,
            effective_interval_seconds=s.effective_interval_seconds,
            poll_health=s.poll_health,
            possible_gap=s.possible_gap,
        )
        for s in statuses
    ]
