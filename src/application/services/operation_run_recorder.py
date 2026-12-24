"""Recorder for the OperationRun audit log (v0.7.7).

Stateless module functions called from the SSE seam
(``src/interface/api/services/sse_operations.py``) to write one row per
long-running operation. Each function delegates to ``execute_use_case``
so the write happens in its own short-lived UoW transaction with the
``user_context`` ContextVar set for RLS enforcement.

Use cases that want to record per-item failures call
:func:`append_run_issues` directly with the run_id threaded through their
emitter wiring. v0.7.7 deliberately keeps the recorder out of the
``OperationBoundEmitter`` to avoid coupling the SSE event stream to the
audit log; future iterations can add an auto-tee if call sites grow.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from src.application.runner import execute_use_case
from src.domain.entities.operation_run import OperationRun, OperationStatus
from src.domain.entities.shared import JsonDict
from src.domain.repositories.uow import UnitOfWorkProtocol


async def start_run(
    *,
    user_id: str,
    operation_type: str,
    operation_id: str | None = None,
    triggered_by_schedule_id: UUID | None = None,
    request_params: JsonDict | None = None,
    initiated_by: str = "manual",
    trigger_detail: str | None = None,
) -> UUID:
    """Insert an ``OperationRun`` row at operation kickoff.

    Returns the new ``run_id`` so the route can pass it to
    :func:`run_sse_operation` for terminal finalization. ``operation_id`` is the
    SSE stream key (set by the seam so snapshot / active-operations endpoints can
    resolve the row). ``triggered_by_schedule_id`` is set by the scheduler so a
    scheduled sync's audit row traces back to its schedule (None for
    user-initiated operations). ``request_params`` records how to re-invoke the
    operation (connector config) so "Retry failed only" can rebuild the call from
    the row — connector strings only, never ids or user_id. ``initiated_by``
    attributes the run in the log — "manual" (the user, default), "assistant"
    (an AI-agent-launched background op), "schedule", or "demand" (a poll pulled
    in by something reading the data). ``trigger_detail`` narrows that further for
    demand runs — "web", "mcp", or "workflow:<run_id>" — so the log answers *why*
    an unattended run happened, not just that it did.
    """

    async def _create(uow: UnitOfWorkProtocol) -> UUID:
        run = OperationRun(
            user_id=user_id,
            operation_type=operation_type,
            started_at=datetime.now(UTC),
            status="running",
            operation_id=operation_id,
            triggered_by_schedule_id=triggered_by_schedule_id,
            request_params=request_params or {},
            initiated_by=initiated_by,
            trigger_detail=trigger_detail,
        )
        async with uow:
            repo = uow.get_operation_run_repository()
            created = await repo.create(run)
            await uow.commit()
            return created.id

    return await execute_use_case(_create, user_id=user_id)


async def finalize_run(
    run_id: UUID,
    *,
    user_id: str,
    status: OperationStatus,
    counts: JsonDict | None = None,
    issues: Sequence[JsonDict] | None = None,
) -> None:
    """Set the terminal fields, merge ``counts``, and append ``issues`` at run end.

    Called from ``run_sse_operation`` on success (``status="complete"``), on a
    handled per-item failure (``status="partial"``), or on failure
    (``status="error"``). Counts merge at the JSONB level so partial counts
    emitted during the run are preserved.

    ``issues`` — the headline failure reason plus one entry per recorded per-item
    failure — is appended in ONE array-concat inside the SAME transaction as the
    status update. Appending separately would let a crash between the writes
    durably finalize a failed run with an empty ``issues`` array, which is the
    "errors: N with no message" symptom itself.
    """

    async def _update(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            repo = uow.get_operation_run_repository()
            await repo.update_status(
                run_id,
                user_id=user_id,
                status=status,
                ended_at=datetime.now(UTC),
                counts=counts,
            )
            if issues:
                await repo.append_issues(run_id, user_id=user_id, issues=issues)
            await uow.commit()

    await execute_use_case(_update, user_id=user_id)


async def append_run_issues(
    run_id: UUID,
    *,
    user_id: str,
    issues: Sequence[JsonDict],
) -> None:
    """Append issue dicts to the run's JSONB ``issues`` array in one write.

    Batch-first: a per-item loop over this function would open one transaction
    per failure. An empty ``issues`` writes nothing.
    """
    if not issues:
        return

    async def _append(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            repo = uow.get_operation_run_repository()
            await repo.append_issues(run_id, user_id=user_id, issues=list(issues))
            await uow.commit()

    await execute_use_case(_append, user_id=user_id)


__all__ = ["append_run_issues", "finalize_run", "start_run"]
