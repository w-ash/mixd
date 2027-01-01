"""One execution path for every sync target, whatever triggered it.

The scheduler heartbeat, a play-surface read, an agent tool call, and a workflow
about to filter on play history all run a sync target through this function. That
matters beyond tidiness: the ``OperationRun`` audit row, the checkpoint update,
and the run-log entry are all produced *here*, so a demand-triggered poll cannot
quietly become a second, invisible class of background work. Extracted from the
scheduler's ``_dispatch_sync``, which now delegates to it.

**Order is the specification.** The poll veto runs *before* ``start_run``, so a
heartbeat that decides not to poll leaves no audit row at all — at a 30-minute
cadence, vetoing after opening the row would write dozens of no-op runs per user
per day and drown the surface it was meant to make legible. The poll lease is held
as a context (:class:`PollHold`), so a crash frees it immediately rather than
leaving the next trigger to wait out the TTL.
"""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from typing import Literal, Self
from uuid import UUID

from attrs import define

from src.application.runner import execute_use_case
from src.application.services.operation_outcome import audit_outcome, failure_issues
from src.application.services.operation_run_recorder import (
    finalize_run_despite_cancellation,
    start_run,
)
from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases._shared.sign_in import sign_in_error
from src.application.use_cases._shared.sync_targets import (
    PollClaim,
    PollOutcome,
    PollTriggerKind,
    SyncOptions,
    SyncTargetSpec,
    TriggerContext,
    sync_operation_type,
    sync_targets,
)
from src.config import get_logger, settings
from src.domain.entities.connector import Connection
from src.domain.entities.operation_run import FAILED_STATUSES
from src.domain.entities.operations import OperationResult
from src.domain.entities.progress import ProgressEmitter
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    SyncAlreadyRunningError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

type SyncRunStatus = Literal["completed", "failed", "vetoed"]


class UnschedulableSyncTargetError(Exception):
    """A schedule names a sync target that no connector has any more.

    Handled by the scheduler as an auto-disable (a maintenance event — a
    connector removed while a schedule for it still exists), NOT as a per-tick
    failure that would re-fire and re-fail forever.
    """

    def __init__(self, target: str) -> None:
        self.target = target
        super().__init__(f"unschedulable sync target {target!r}")


@define(frozen=True, slots=True)
class SyncTargetRunOutcome:
    """What one run produced, for the caller's own bookkeeping."""

    status: SyncRunStatus
    run_id: UUID | None = None
    # Leak-safe summary suitable for schedules.last_error; set only on failure.
    error_label: str | None = None
    # Set when the target's own policy declined to run — the caller decides
    # whether that is a skip, a no-op, or something to report.
    veto_reason: str | None = None
    # What the work returned, or what stopped it, for a caller that shows it.
    result: OperationResult | None = None
    error: Exception | None = None


def safe_failure_message(exc: Exception) -> str:
    """A leak-safe failure summary for ``schedules.last_error``.

    Deliberately the exception CLASS name, never ``str(exc)``: a connector error
    can embed an OAuth token or a signed URL in its message, and this value is
    surfaced in the UI failure banner. The class name (e.g. ``HTTPStatusError``,
    ``SpotifyAuthError``) is enough to triage; full detail lives in the per-run
    audit row that ``triggered_by_schedule_id`` links back to.

    A sign-in that the user has to renew is the exception. mixd writes that message
    itself, and nothing else tells the user what to do.

    Public and shared with the scheduler, which needs the same guarantee for the
    errors that reach it outside a dispatch. A second copy would let the rule
    fork — one caller widening the redaction while the other keeps persisting a
    raw connector message the UI renders.
    """
    if isinstance(exc, ConnectorAuthRequiredError):
        return str(exc)
    return type(exc).__name__


@define(slots=True)
class PollHold:
    """The right to run a target, held while the work goes on.

    A target without a policy grants it to everyone. Leaving the context gives the
    result back to the target, which then lets the next run in.
    """

    spec: SyncTargetSpec
    context: TriggerContext
    claim: PollClaim
    result: OperationResult | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self.spec.finish_poll is None:
            return
        # Suppressed: the sync itself already succeeded or failed on its own
        # terms, and a bookkeeping error here must not mask that. The lease's
        # TTL is the backstop if this write is the thing that failed.
        #
        # CancelledError is listed explicitly because it is a BaseException
        # and would otherwise escape: a deploy cancelling this task mid-poll
        # would re-raise at *this* await, skip the release, and strand the
        # lease for the full TTL. Suppressing it here only lets the release
        # finish — the cancellation still propagates from the enclosing
        # frame, so the caller drains normally.
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await self.spec.finish_poll(
                PollOutcome(
                    context=self.context,
                    claim=self.claim,
                    succeeded=self.result is not None and not self.result.is_failure,
                    result=self.result,
                )
            )


async def _ask_to_run(
    spec: SyncTargetSpec,
    user_id: str,
    trigger: PollTriggerKind,
    max_age: timedelta | None = None,
) -> PollHold:
    context = TriggerContext(
        user_id=user_id,
        service=spec.service,
        trigger=trigger,
        now=datetime.now(UTC),
        max_age=max_age,
    )
    claim = (
        PollClaim(granted=True)
        if spec.try_begin_poll is None
        else await spec.try_begin_poll(context)
    )
    return PollHold(spec, context, claim)


async def hold_by_hand(spec: SyncTargetSpec, user_id: str) -> PollHold:
    """Take the right to run a target for a user who asked for it.

    How long ago the last run was doesn't matter, but two at once would both compare
    with the same last state, and store one play twice.

    Raises:
        SyncAlreadyRunningError: If the target runs already.
    """
    hold = await _ask_to_run(spec, user_id, "manual")
    if not hold.claim.granted:
        raise SyncAlreadyRunningError(spec.label)
    return hold


async def run_sync_target(
    user_id: str,
    target: str,
    *,
    initiated_by: str,
    trigger: PollTriggerKind = "schedule",
    trigger_detail: str | None = None,
    triggered_by_schedule_id: UUID | None = None,
    max_age: timedelta | None = None,
) -> SyncTargetRunOutcome:
    """Run one sync target for a trigger that nobody waits on.

    The target's own policy may decline.

    A ``CancelledError`` passes through to the caller: a shutdown mid-sync is a
    drain rather than a fault, and the caller releases its own claim.
    """
    spec = _known_target(target)
    hold = await _ask_to_run(spec, user_id, trigger, max_age)
    if not hold.claim.granted:
        # Debug, not warning: declining to poll is the expected outcome of
        # most heartbeats, and the conditions worth a user's attention (a
        # missing scope) surface on the connector card instead.
        logger.debug(
            "Sync target declined to run",
            target=target,
            trigger=trigger,
            reason=hold.claim.veto_reason,
        )
        return SyncTargetRunOutcome(status="vetoed", veto_reason=hold.claim.veto_reason)

    async with hold:
        outcome = await _run_and_record(
            spec,
            user_id,
            target,
            initiated_by=initiated_by,
            # A page or a workflow waits for a demand run.
            options=SyncOptions(
                urgent=trigger == "demand",
                time_limit=_scheduled_time_limit() if trigger == "schedule" else None,
            ),
            trigger_detail=trigger_detail,
            triggered_by_schedule_id=triggered_by_schedule_id,
        )
        hold.result = outcome.result
        return outcome


async def run_sync_by_hand(
    user_id: str,
    target: str,
    options: SyncOptions,
    *,
    emitter: ProgressEmitter | None = None,
) -> SyncTargetRunOutcome:
    """Run one sync target for a user who waits for it.

    Raises:
        ValueError: If the target doesn't take one of the options.
        SyncAlreadyRunningError: If the target runs already.
    """
    spec = _known_target(target)
    spec.check(options)
    async with await hold_by_hand(spec, user_id) as hold:
        outcome = await _run_and_record(
            spec,
            user_id,
            target,
            initiated_by="manual",
            options=options,
            emitter=emitter,
        )
        hold.result = outcome.result
        return outcome


def _scheduled_time_limit() -> timedelta:
    """Two thirds of what the scheduler gives a run, so the last batch still fits."""
    return timedelta(seconds=settings.scheduler.dispatch_timeout_seconds) * 2 / 3


def _known_target(target: str) -> SyncTargetSpec:
    spec = sync_targets().get(target)
    if spec is None:
        raise UnschedulableSyncTargetError(target)
    return spec


async def _require_permission(spec: SyncTargetSpec, user_id: str) -> None:
    """Refuse the run if the sign-in lacks a permission that it needs.

    An earlier sign-in can lack it. A schedule and the CLI ask nobody before, and the
    service would only say that it refuses each request.
    """

    async def _ask(uow: UnitOfWorkProtocol) -> Connection:
        async with uow:
            return await uow.get_connection_provider().connection(
                spec.service, user_id, spec.capability
            )

    connection = await execute_use_case(_ask, user_id=user_id)
    if connection.state == "scope_missing":
        service = default_connector_catalog().describe(spec.service)
        raise sign_in_error(service, connection)


async def _run_and_record(
    spec: SyncTargetSpec,
    user_id: str,
    target: str,
    *,
    initiated_by: str,
    options: SyncOptions | None = None,
    emitter: ProgressEmitter | None = None,
    trigger_detail: str | None = None,
    triggered_by_schedule_id: UUID | None = None,
) -> SyncTargetRunOutcome:
    """Do the work and write its one audit row.

    Reads two distinct failure signals, because the sync use cases report a
    handled failure by *returning* an ``OperationResult`` rather than raising —
    without the second check, a failed sync would be recorded as a clean fire.

    The audit row is written through the same
    :mod:`~src.application.services.operation_outcome` mapping the SSE seam uses,
    so a nightly import that resolved 480 of 500 tracks records as ``partial``
    with real counts and the failed tracks named — identical to what the user
    would have seen had they clicked Sync themselves. Unattended runs are the
    whole point of the run log: nobody was watching when it happened.
    """
    run_id = await start_run(
        user_id=user_id,
        operation_type=sync_operation_type(target),
        triggered_by_schedule_id=triggered_by_schedule_id,
        initiated_by=initiated_by,
        trigger_detail=trigger_detail,
    )

    try:
        await _require_permission(spec, user_id)
        result = await spec.run(user_id, options, emitter)
    except asyncio.CancelledError:
        _ = await finalize_run_despite_cancellation(
            run_id,
            user_id=user_id,
            status="error",
            issues=[
                {
                    "message": "Stopped before it finished. Run it again: what it"
                    " saved is kept, and nothing is saved twice."
                }
            ],
        )
        raise
    except Exception as exc:
        # The audit row gets the full message where `error_label` gets only
        # the class name: `schedules.last_error` is a persistent banner on the
        # connector card, whereas the run row is the per-run detail view
        # `safe_failure_message` points at for triage. Without this an
        # unattended crash finalizes as a bare "error" with no reason —
        # exactly the "No issues recorded" gap the run log exists to close.
        # str(exc) is empty for argument-less exceptions, where the type name
        # is the only reason left and a blank issue is worse than none.
        reason = str(exc)[:500] or type(exc).__name__
        if await finalize_run_despite_cancellation(
            run_id,
            user_id=user_id,
            status="error",
            issues=[{"message": reason}],
        ):
            raise asyncio.CancelledError from exc
        return SyncTargetRunOutcome(
            status="failed",
            run_id=run_id,
            error_label=safe_failure_message(exc),
            error=exc,
        )

    # Two questions, deliberately answered separately from the same result.
    # `is_failure` is the HEALTH signal: it drives the poll backoff and
    # `schedules.last_error`, and treats a partial run as failed because
    # something did go wrong. `audit_outcome` is the run log's presentation
    # split — `partial` when work still landed — and is shared verbatim with
    # the SSE seam so a scheduled run and the manual run of the same import
    # can never be recorded differently.
    status, counts = audit_outcome(result)
    # One call, so status + counts + issues land in a single transaction:
    # an unattended run that finalized its status and then crashed before
    # its issues is the "errors: N with no message" symptom made durable.
    if await finalize_run_despite_cancellation(
        run_id,
        user_id=user_id,
        status=status,
        counts=counts,
        issues=failure_issues(result) if status in FAILED_STATUSES else None,
    ):
        raise asyncio.CancelledError
    return SyncTargetRunOutcome(
        status="failed" if result.is_failure else "completed",
        run_id=run_id,
        error_label="sync reported errors" if result.is_failure else None,
        result=result,
    )
