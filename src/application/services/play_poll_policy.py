"""Poll policy for the services whose recent plays mixd polls.

The application-side half of adaptive polling: gathers what the pure decision
function needs, claims the lease, and folds the result back into persisted state.
The judgement itself lives in ``domain/services/play_poll_decision`` — this module
only does I/O and wiring.

Module functions rather than ``*UseCase`` classes, deliberately. These are hooks
hanging off a sync-target descriptor, invoked by a background runner rather than
by a route, and giving them Command/Result envelopes would add a shape nothing
consumes while pulling them into the use-case parity registry.
"""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from math import ceil
from typing import Final

from attrs import define, evolve

from src.application.runner import execute_use_case
from src.application.services.schedule_signal import notify_schedule_changed
from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases._shared.sync_targets import (
    PollClaim,
    PollOutcome,
    TriggerContext,
    sync_target_name,
)
from src.config import get_logger
from src.domain.entities.connector import PlayPolling
from src.domain.entities.operations import OperationResult, SyncCheckpoint
from src.domain.entities.schedule import Schedule
from src.domain.entities.shared import JsonDict
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.domain.services.play_poll_decision import (
    BASE_INTERVAL_SECONDS,
    CLAIM_TTL,
    PollDecisionInputs,
    PollState,
    apply_poll_result,
    decide_poll,
)

logger = get_logger(__name__)

_ENTITY: Final = "plays"


def _polling(service: str) -> PlayPolling:
    """What the connector declares about its feed of recent plays.

    Raises:
        ValueError: If mixd doesn't poll the plays of this service.
    """
    polling = default_connector_catalog().describe(service).play_polling
    if polling is None:
        raise ValueError(f"{service} does not support play polling")
    return polling


def newest_scrobble(checkpoints: Iterable[SyncCheckpoint]) -> datetime | None:
    """When a service that also records plays of other services last gave us one."""
    scrobblers = {
        connector.name
        for connector in default_connector_catalog().list_descriptors()
        if connector.scrobbles_for_others
    }
    return max(
        (
            checkpoint.last_timestamp
            for checkpoint in checkpoints
            if checkpoint.entity_type == _ENTITY
            and checkpoint.service in scrobblers
            and checkpoint.last_timestamp is not None
        ),
        default=None,
    )


@define(frozen=True, slots=True)
class _ClaimPayload:
    """Pre-poll state carried through the run to ``finish_poll``.

    Re-reading these afterwards would cost a second round trip on a database we
    are trying to let sleep, and would read *post*-poll values where the fold
    needs the pre-poll ones.
    """

    state: PollState
    cap_seconds: int


async def try_begin_poll(context: TriggerContext) -> PollClaim:
    """Decide whether this trigger polls, and claim the lease if so.

    One transaction, one read of everything the decision needs — this runs on
    every play-surface read, so a second round trip here is a second reason to
    wake a suspended database.
    """
    service = context.service
    polling = _polling(service)

    async def _decide(uow: UnitOfWorkProtocol) -> PollClaim:
        connection = await uow.get_connection_provider().connection(
            service, context.user_id, "history_import_api"
        )

        async with uow:
            repo = uow.get_checkpoint_repository()
            checkpoints = await repo.list_for_user(context.user_id)
            own = next(
                (
                    checkpoint
                    for checkpoint in checkpoints
                    if (checkpoint.service, checkpoint.entity_type)
                    == (service, _ENTITY)
                ),
                None,
            )

            state = PollState.from_json(own.poll_state if own else None)
            inputs = PollDecisionInputs(
                now=context.now,
                trigger=context.trigger,
                last_polled_at=own.last_polled_at if own else None,
                state=state,
                sign_in_usable=connection.usable,
                polling=polling,
                last_scrobble=newest_scrobble(checkpoints),
            )
            decision = decide_poll(inputs)
            if not decision.should_poll:
                return PollClaim(granted=False, veto_reason=decision.veto_reason)

            # The caller may demand tighter freshness than the target's cadence.
            max_age = (
                min(context.max_age, decision.max_age)
                if context.max_age is not None
                else decision.max_age
            )
            won = await repo.try_claim_poll(
                context.user_id,
                service,
                _ENTITY,
                now=context.now,
                max_age=max_age,
                claim_ttl=CLAIM_TTL,
            )
            await uow.commit()
            if not won:
                # Another trigger is already polling, or beat us to it. Both are
                # successful single-flight outcomes, not errors.
                return PollClaim(granted=False, veto_reason="claimed_elsewhere")
            return PollClaim(
                granted=True,
                payload=_ClaimPayload(state=state, cap_seconds=decision.cap_seconds),
            )

    return await execute_use_case(_decide, user_id=context.user_id)


# The ingested-observations metric, by the name each import shape gives it.
#
# The two-phase orchestrator this channel runs through builds a *combined*
# result and renames the ingestion phase's ``imported`` to ``connector_plays``
# (``play_import_orchestrator._combine_phase_results``). Reading only
# ``imported`` therefore always yielded 0 and made every productive poll look
# empty, stretching the interval while the user was actively listening — the
# inverse of the control law. Single-phase importers still emit ``imported``
# (``domain/results.py``), so both names are accepted, most specific first.
_INGESTED_KEYS: Final = ("connector_plays", "imported")


def _metric(counts: JsonDict, *names: str) -> int:
    """First present integer metric among ``names``, else 0."""
    for name in names:
        value = counts.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return 0


def _counts(result: object) -> tuple[int, int]:
    """``(raw_plays, ingested)`` from an import result, or zeros.

    Two counts because they answer different questions — see
    ``apply_poll_result``. A non-``OperationResult`` return carries neither.
    """
    if not isinstance(result, OperationResult):
        return 0, 0
    counts = result.to_counts()
    return _metric(counts, "raw_plays"), _metric(counts, *_INGESTED_KEYS)


async def finish_poll(outcome: PollOutcome) -> None:
    """Release the lease, persist the new backoff state, and re-time the wake.

    Writing the new interval onto the schedule row is what makes the backoff a
    cost mechanism rather than only a politeness one: the scheduler wakes on
    ``next_run_at``, so a stretched interval lets the database stay suspended
    instead of waking every 30 minutes to be told there is nothing to do.
    """
    payload = outcome.claim.payload
    if not isinstance(payload, _ClaimPayload):
        # try_begin_poll always attaches one on a granted claim; being defensive
        # here keeps a bookkeeping mismatch from stranding the lease.
        payload = _ClaimPayload(state=PollState(), cap_seconds=BASE_INTERVAL_SECONDS)

    context = outcome.context
    target = sync_target_name(context.service, _ENTITY)
    raw_plays, ingested = _counts(outcome.result)
    next_state = apply_poll_result(
        payload.state,
        trigger=context.trigger,
        succeeded=outcome.succeeded,
        raw_plays=raw_plays,
        imported=ingested,
        window_limit=_polling(context.service).window,
        cap_seconds=payload.cap_seconds,
        plays_missed=isinstance(outcome.result, OperationResult)
        and outcome.result.plays_missed,
        jitter_key=context.user_id,
    )
    # Up, never down: a schedule shorter than the interval comes too early.
    interval_minutes = ceil(next_state.interval_seconds / 60)

    async def _persist(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            await uow.get_checkpoint_repository().finish_poll(
                context.user_id,
                context.service,
                _ENTITY,
                # Only a successful poll advances the freshness gate. A failure
                # that moved it would make a broken connector look healthy.
                polled_at=context.now if outcome.succeeded else None,
                poll_state=next_state.to_json(),
            )
            schedules = uow.get_schedule_repository()
            await schedules.set_poll_interval(
                user_id=context.user_id,
                sync_target=target,
                interval_minutes=interval_minutes,
            )
            if context.trigger != "schedule":
                # No scheduler release follows such a poll, so nothing else
                # would push the wake time out — leaving the heartbeat to fire
                # moments after a poll that just succeeded.
                await schedules.set_next_run_at(
                    user_id=context.user_id,
                    sync_target=target,
                    next_run_at=context.now
                    + timedelta(seconds=next_state.interval_seconds),
                )
            await uow.commit()

    await execute_use_case(_persist, user_id=context.user_id)


async def enable_play_polling(user_id: str, service: str) -> None:
    """Create or re-enable this user's play-poll schedule at the base cadence.

    Called when a grant lands that includes recently-played. Force-enables rather
    than preserving a previous disabled state: re-consenting to a scope whose only
    purpose is this feature is explicit intent to use it. The interval resets to
    base because a fresh grant is exactly when stored backoff state is least
    trustworthy — the account may have been silent for weeks.

    Writes through the repository rather than ``UpsertScheduleUseCase``, which
    validates against the *user-schedulable* set and would reject a self-managed
    target.
    """
    target = sync_target_name(service, _ENTITY)

    async def _enable(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            repo = uow.get_schedule_repository()
            existing = await repo.get_for_target(user_id=user_id, sync_target=target)
            base_minutes = BASE_INTERVAL_SECONDS // 60
            now = datetime.now(UTC)
            if existing is None:
                await repo.create(
                    Schedule(
                        user_id=user_id,
                        sync_target=target,
                        interval_minutes=base_minutes,
                        status="enabled",
                        next_run_at=now,
                    )
                )
            else:
                await repo.update_schedule(
                    Schedule(
                        user_id=user_id,
                        sync_target=target,
                        interval_minutes=base_minutes,
                        status="enabled",
                        next_run_at=now,
                        id=existing.id,
                    ),
                    user_id=user_id,
                )
            await uow.commit()

    await execute_use_case(_enable, user_id=user_id)
    # A newly-enabled schedule is due immediately; wake a parked loop rather than
    # letting it sleep out its current interval.
    notify_schedule_changed()


@define(frozen=True, slots=True)
class PlayPollingState:
    """Whether the heartbeat is on for a user, and at what live cadence."""

    enabled: bool
    interval_minutes: int | None = None
    next_run_at: datetime | None = None


async def get_play_polling_state(user_id: str, service: str) -> PlayPollingState:
    """Read the current polling state. Absent schedule reads as off."""
    target = sync_target_name(service, _ENTITY)

    async def _read(uow: UnitOfWorkProtocol) -> PlayPollingState:
        async with uow:
            existing = await uow.get_schedule_repository().get_for_target(
                user_id=user_id, sync_target=target
            )
        if existing is None:
            return PlayPollingState(enabled=False)
        return PlayPollingState(
            enabled=existing.status == "enabled",
            interval_minutes=existing.interval_minutes,
            next_run_at=existing.next_run_at,
        )

    return await execute_use_case(_read, user_id=user_id)


async def set_play_polling(
    user_id: str, service: str, *, enabled: bool
) -> PlayPollingState:
    """Turn the heartbeat on or off, creating the schedule row if needed.

    The reachable counterpart to the auth-callback hook. Without it, a user who
    consented before this feature existed had a valid grant, no schedule row, and
    no way to create one: the Sync card's switch renders disabled with nothing to
    toggle, and the generic upsert route rejects this target by design.
    """
    if enabled:
        await enable_play_polling(user_id, service)
    else:
        await disable_play_polling(user_id, service)
    return await get_play_polling_state(user_id, service)


async def sync_play_polling_after_auth(user_id: str, service: str) -> None:
    """Enable polling if the new sign-in can read recent plays. Never raises.

    Called from the OAuth callback and the CLI auth flow. Swallowing is the point:
    the user has just authorised successfully, and failing that flow over a
    scheduling side effect would be a worse outcome than not polling — the next
    connect, or the user enabling it from the Sync page, recovers.
    """
    try:
        connection = await execute_use_case(
            lambda uow: uow.get_connection_provider().connection(
                service, user_id, "history_import_api"
            ),
            user_id=user_id,
        )
        if connection.usable:
            await enable_play_polling(user_id, service)
    except Exception:
        logger.warning(
            "Could not enable play polling after auth",
            user_id=user_id,
            service=service,
            exc_info=True,
        )


async def _forget_the_last_poll(user_id: str, service: str) -> None:
    """Let the next poll start anew, as the first one of an account.

    A feed without times says what is new only by comparison with the last poll. The
    next sign-in can be for another account, or come weeks later, and each of its
    songs would be stored as a play of an invented time.
    """

    async def _forget(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            repo = uow.get_checkpoint_repository()
            checkpoint = await repo.get_sync_checkpoint(user_id, service, _ENTITY)
            if checkpoint is not None and checkpoint.cursor is not None:
                _ = await repo.save_sync_checkpoint(evolve(checkpoint, cursor=None))
                await uow.commit()

    await execute_use_case(_forget, user_id=user_id)


async def stop_play_polling_after_disconnect(user_id: str, service: str) -> None:
    """Disable polling when the service is disconnected. Never raises.

    Same reasoning inverted: the token is already gone, so the disconnect itself
    has succeeded. A poller left enabled without a token vetoes every tick on the
    dead sign-in anyway — untidy, not harmful.
    """
    try:
        if not _polling(service).dated:
            await _forget_the_last_poll(user_id, service)
        await disable_play_polling(user_id, service)
    except Exception:
        logger.warning(
            "Could not disable play polling after disconnect",
            user_id=user_id,
            service=service,
            exc_info=True,
        )


async def disable_play_polling(user_id: str, service: str) -> None:
    """Disable this user's play-poll schedule. Tolerates there being none.

    Called on disconnect. Disabling rather than deleting preserves the run
    history, and a later reconnect re-enables the same row.
    """
    target = sync_target_name(service, _ENTITY)

    async def _disable(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            repo = uow.get_schedule_repository()
            existing = await repo.get_for_target(user_id=user_id, sync_target=target)
            if existing is None:
                return
            await repo.update_schedule(
                Schedule(
                    user_id=user_id,
                    sync_target=target,
                    interval_minutes=existing.interval_minutes,
                    status="disabled",
                    next_run_at=existing.next_run_at,
                    id=existing.id,
                ),
                user_id=user_id,
            )
            await uow.commit()

    await execute_use_case(_disable, user_id=user_id)
