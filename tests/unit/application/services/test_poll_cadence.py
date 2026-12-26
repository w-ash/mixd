"""The poll decision and the schedule agree about when the next poll is due.

Each has its own arithmetic: the schedule counts whole minutes from the end of a run,
the decision seconds from its start.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from hypothesis import given, settings, strategies as st

from src.application.services import play_poll_policy
from src.application.services.play_poll_policy import _ClaimPayload, finish_poll
from src.application.services.schedule_timing import compute_next_run
from src.application.use_cases._shared.sync_targets import (
    PollClaim,
    PollOutcome,
    TriggerContext,
)
from src.domain.entities.connector import PlayPolling
from src.domain.entities.schedule import Schedule
from src.domain.services.play_poll_decision import (
    PollDecisionInputs,
    PollState,
    decide_poll,
)
from tests.fixtures import make_mock_uow

_TWO_HOURS = 2 * 60 * 60


async def _stored_interval(state: PollState, *, started: datetime) -> int:
    """The minutes that a failed poll, which keeps its interval, writes back."""
    uow = make_mock_uow()

    async def _execute(factory, user_id=None):
        return await factory(uow)

    with patch.object(play_poll_policy, "execute_use_case", _execute):
        await finish_poll(
            PollOutcome(
                context=TriggerContext(
                    user_id="u1", service="apple", trigger="schedule", now=started
                ),
                claim=PollClaim(
                    granted=True,
                    payload=_ClaimPayload(state=state, cap_seconds=_TWO_HOURS),
                ),
                succeeded=False,
            )
        )
    schedules: AsyncMock = uow.get_schedule_repository()
    return schedules.set_poll_interval.await_args.kwargs["interval_minutes"]


@given(
    interval_seconds=st.integers(min_value=15 * 60, max_value=_TWO_HOURS),
    after_the_hour=st.timedeltas(min_value=timedelta(0), max_value=timedelta(hours=1)),
    took=st.timedeltas(min_value=timedelta(0), max_value=timedelta(minutes=5)),
)
@settings(max_examples=60, deadline=None)
async def test_the_run_that_the_schedule_plans_next_polls(
    interval_seconds: int, after_the_hour: timedelta, took: timedelta
) -> None:
    started = datetime(2026, 1, 1, 12, tzinfo=UTC) + after_the_hour
    state = PollState(interval_seconds=interval_seconds)
    minutes = await _stored_interval(state, started=started)
    planned = compute_next_run(
        Schedule(user_id="u1", sync_target="apple:plays", interval_minutes=minutes),
        now=started + took,
    )

    decision = decide_poll(
        PollDecisionInputs(
            now=planned,
            trigger="schedule",
            last_polled_at=started,
            state=state,
            sign_in_usable=True,
            polling=PlayPolling(window=30, dated=False),
        )
    )

    assert decision.should_poll is True
    # The claim asks the same question once more, and is just as strict.
    assert started < planned - decision.max_age
    # Two hours at most, and the minute that the schedule rounds by.
    assert planned - started <= timedelta(hours=2, minutes=1) + took
