"""Unit tests for the play-poll policy, on each service that mixd polls.

The judgement lives in the pure domain function and is tested there. What matters
here is the wiring: that the lease decides single-flight, that a failed poll does
not advance the freshness gate, and that the new interval reaches the schedule row
— the last being the whole reason the backoff saves money rather than just being
polite.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.application.services import play_poll_policy
from src.application.services.play_poll_policy import (
    _ClaimPayload,
    finish_poll,
    try_begin_poll,
)
from src.application.use_cases._shared.sync_targets import (
    PollClaim,
    PollOutcome,
    TriggerContext,
)
from src.domain.entities.connector import Connection
from src.domain.entities.operations import OperationResult, SyncCheckpoint
from src.domain.entities.schedule import Schedule
from src.domain.services.play_poll_decision import (
    BASE_INTERVAL_SECONDS,
    PollState,
)
from tests.fixtures import make_mock_uow

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 7, 27, 12, 0, tzinfo=UTC)


@pytest.fixture(params=["spotify", "apple"])
def service(request: pytest.FixtureRequest) -> str:
    return request.param


def _ctx(service: str, trigger: str = "schedule", **kwargs: object) -> TriggerContext:
    base: dict[str, object] = {
        "user_id": "u1",
        "service": service,
        "trigger": trigger,
        "now": _NOW,
    }
    return TriggerContext(**(base | kwargs))  # pyright: ignore[reportArgumentType]


def _checkpoint(service: str, **kwargs: object) -> SyncCheckpoint:
    base: dict[str, object] = {
        "user_id": "u1",
        "service": service,
        "entity_type": "plays",
    }
    return SyncCheckpoint(**(base | kwargs))  # pyright: ignore[reportArgumentType]


def _uow_with(
    checkpoints: Sequence[SyncCheckpoint] = (),
    *,
    usable: bool = True,
    **repo_kw,
):
    """A mock UoW whose user has these checkpoints.

    ``usable`` is the verdict on the user's sign-in.
    """
    uow = make_mock_uow()
    repo = uow.get_checkpoint_repository()
    repo.list_for_user = AsyncMock(return_value=list(checkpoints))
    for k, v in repo_kw.items():
        setattr(repo, k, v)

    connections = MagicMock()
    connections.connection = AsyncMock(
        return_value=Connection(state="usable" if usable else "reconnect")
    )
    uow.get_connection_provider = MagicMock(return_value=connections)
    return uow


def _run_with(uow):
    """Patch execute_use_case so the policy runs against a mock UoW."""

    async def _execute(factory, user_id=None):
        return await factory(uow)

    return patch.object(play_poll_policy, "execute_use_case", _execute)


class TestTryBeginPoll:
    async def test_claims_when_due(self, service: str) -> None:
        # A stored cursor means this poll resumes; no Last.fm checkpoint means
        # the service is the sole observer, so the stretch caps at 2h.
        checkpoints = [
            _checkpoint(service, cursor="c1", last_polled_at=_NOW - timedelta(hours=2)),
            # Another service's poll, a moment ago, says nothing about this one.
            _checkpoint("lastfm", cursor="c2", last_polled_at=_NOW),
        ]
        claim_mock = AsyncMock(return_value=True)
        uow = _uow_with(checkpoints, try_claim_poll=claim_mock)
        with _run_with(uow):
            claim = await try_begin_poll(_ctx(service))

        assert claim.granted is True
        assert claim.payload == _ClaimPayload(
            state=PollState(), cap_seconds=2 * 60 * 60
        )
        assert claim_mock.await_args.args == ("u1", service, "plays")
        assert claim_mock.await_args.kwargs["now"] == _NOW
        assert claim_mock.await_args.kwargs["claim_ttl"] == timedelta(minutes=15)
        uow.commit.assert_awaited_once()

    async def test_a_sign_in_that_cannot_read_plays_vetoes_without_touching_the_lease(
        self, service: str
    ) -> None:
        # A scope gap already surfaces as "re-connect needed" on the connector
        # card; claiming and failing here would add nothing but noise.
        claim_mock = AsyncMock(return_value=True)
        uow = _uow_with(usable=False, try_claim_poll=claim_mock)
        with _run_with(uow):
            claim = await try_begin_poll(_ctx(service))

        assert claim.granted is False
        assert claim.veto_reason == "sign_in_unusable"
        claim_mock.assert_not_awaited()

    async def test_losing_the_lease_is_a_veto_not_an_error(self, service: str) -> None:
        """Concurrent triggers collapse into one import.

        The loser must return a plain veto: two triggers racing is the *expected*
        path (a page load and the heartbeat can easily coincide), not a fault.
        """
        uow = _uow_with(try_claim_poll=AsyncMock(return_value=False))
        with _run_with(uow):
            claim = await try_begin_poll(_ctx(service))

        assert claim.granted is False
        assert claim.veto_reason == "claimed_elsewhere"

    async def test_a_tighter_caller_max_age_wins(self, service: str) -> None:
        # A demand caller may require fresher data than the target's own cadence.
        # The claim must be made under the tighter of the two, or the SQL guard
        # would let through a poll the decision would have rejected.
        claim_mock = AsyncMock(return_value=True)
        uow = _uow_with(try_claim_poll=claim_mock)
        with _run_with(uow):
            await try_begin_poll(_ctx(service, "demand", max_age=timedelta(minutes=2)))

        assert claim_mock.await_args.kwargs["max_age"] == timedelta(minutes=2)

    @pytest.mark.parametrize(
        ("polled", "scrobbler", "hours"),
        [
            # A recent scrobble means that a missed window is recoverable.
            ("spotify", "lastfm", 24),
            # Apple never says when a song was played, so the gap has to stay small.
            ("apple", "lastfm", 2),
            # Apple records only its own plays, so it covers nothing for Spotify.
            ("spotify", "apple", 2),
        ],
    )
    async def test_a_recent_scrobble_relaxes_the_cap_of_a_dated_feed(
        self, polled: str, scrobbler: str, hours: int
    ) -> None:
        checkpoints = [
            _checkpoint(polled),
            _checkpoint(scrobbler, last_timestamp=_NOW - timedelta(days=1)),
        ]
        uow = _uow_with(checkpoints, try_claim_poll=AsyncMock(return_value=True))
        with _run_with(uow):
            claim = await try_begin_poll(_ctx(polled))

        payload = claim.payload
        assert payload is not None
        assert payload.cap_seconds == hours * 60 * 60  # pyright: ignore[reportAttributeAccessIssue]


class TestFinishPoll:
    @staticmethod
    def _outcome(
        service: str, *, succeeded: bool, result: object, trigger: str = "schedule"
    ):
        return PollOutcome(
            context=_ctx(service, trigger),
            claim=PollClaim(
                granted=True,
                payload=_ClaimPayload(state=PollState(), cap_seconds=7200),
            ),
            succeeded=succeeded,
            result=result,
        )

    @staticmethod
    def _import_result(*, raw: int, imported: int) -> OperationResult:
        """A result shaped like what the two-phase orchestrator actually returns.

        The metric names matter and are the reason this is a helper rather than
        an inline literal: ``_combine_phase_results`` renames the ingestion
        phase's ``imported`` to ``connector_plays``, and a test that invented an
        ``imported`` metric is exactly what let a broken read pass review.
        """
        r = OperationResult(operation_name="import")
        r.summary_metrics.add("raw_plays", raw, "Raw Plays Found", significance=0)
        r.summary_metrics.add(
            "connector_plays", imported, "Connector Plays Ingested", significance=1
        )
        r.summary_metrics.add(
            "track_plays", imported, "Track Plays Created", significance=2
        )
        return r

    async def test_successful_poll_advances_the_gate(self, service: str) -> None:
        uow = _uow_with()
        with _run_with(uow):
            await finish_poll(
                self._outcome(
                    service,
                    succeeded=True,
                    result=self._import_result(raw=3, imported=3),
                )
            )

        kwargs = uow.get_checkpoint_repository().finish_poll.await_args.kwargs
        assert kwargs["polled_at"] == _NOW

    async def test_failed_poll_releases_the_lease_without_advancing_the_gate(
        self, service: str
    ) -> None:
        """A broken connector must not look recently checked.

        Advancing on failure would make the health surface report "healthy" for
        an integration that has not fetched anything in days.
        """
        uow = _uow_with()
        with _run_with(uow):
            await finish_poll(self._outcome(service, succeeded=False, result=None))

        repo = uow.get_checkpoint_repository()
        kwargs = repo.finish_poll.await_args.kwargs
        assert kwargs["polled_at"] is None
        # Still called at all — the lease is released either way.
        repo.finish_poll.assert_awaited_once()

    async def test_the_new_interval_reaches_the_schedule_row(
        self, service: str
    ) -> None:
        """The mechanism that turns backoff into a cost saving.

        The scheduler wakes on ``next_run_at``, which derives from this interval.
        Without the write-back the heartbeat keeps firing every 30 minutes and
        waking the database just to be told there is nothing to do.
        """
        uow = _uow_with()
        with _run_with(uow):
            await finish_poll(
                self._outcome(
                    service,
                    succeeded=True,
                    result=self._import_result(raw=0, imported=0),
                )
            )

        kwargs = uow.get_schedule_repository().set_poll_interval.await_args.kwargs
        assert kwargs["sync_target"] == f"{service}:plays"
        # An empty poll stretched past the base cadence.
        assert kwargs["interval_minutes"] > BASE_INTERVAL_SECONDS // 60

    @pytest.mark.parametrize(
        ("polled", "plays", "minutes"),
        [("spotify", 50, 15), ("spotify", 20, 30), ("apple", 30, 15)],
    )
    async def test_a_window_is_full_at_the_size_that_the_service_declares(
        self, polled: str, plays: int, minutes: int
    ) -> None:
        uow = _uow_with()
        with _run_with(uow):
            await finish_poll(
                self._outcome(
                    polled,
                    succeeded=True,
                    result=self._import_result(raw=plays, imported=plays),
                )
            )

        kwargs = uow.get_schedule_repository().set_poll_interval.await_args.kwargs
        assert kwargs["interval_minutes"] == minutes

    @pytest.mark.parametrize("missed", [True, False])
    async def test_the_warning_comes_from_the_importer(
        self, service: str, missed: bool
    ) -> None:
        result = self._import_result(raw=50, imported=50)
        result.metadata["plays_missed"] = missed
        uow = _uow_with()
        with _run_with(uow):
            await finish_poll(self._outcome(service, succeeded=True, result=result))

        kwargs = uow.get_checkpoint_repository().finish_poll.await_args.kwargs
        assert kwargs["poll_state"]["possible_gap"] is missed

    @pytest.mark.parametrize("trigger", ["demand", "manual"])
    async def test_a_poll_outside_the_schedule_pushes_the_next_wake_out(
        self, service: str, trigger: str
    ) -> None:
        # No scheduler release follows such a poll, so without this the
        # heartbeat would fire moments after a poll that just succeeded.
        uow = _uow_with()
        with _run_with(uow):
            await finish_poll(
                self._outcome(
                    service,
                    succeeded=True,
                    result=self._import_result(raw=1, imported=1),
                    trigger=trigger,
                )
            )

        # A productive poll resets to the 30-minute base cadence.
        uow.get_schedule_repository().set_next_run_at.assert_awaited_once_with(
            user_id="u1",
            sync_target=f"{service}:plays",
            next_run_at=_NOW + timedelta(minutes=30),
        )

    async def test_scheduled_poll_leaves_next_run_at_to_the_scheduler(
        self, service: str
    ) -> None:
        # The scheduler recomputes it from a fresh read inside its own claim
        # transaction; writing it here too would race that path for no gain.
        uow = _uow_with()
        with _run_with(uow):
            await finish_poll(
                self._outcome(
                    service,
                    succeeded=True,
                    result=self._import_result(raw=1, imported=1),
                )
            )

        uow.get_schedule_repository().set_next_run_at.assert_not_awaited()


class TestEnableDisable:
    """The lifecycle hooks that decide whether polling ever runs at all."""

    async def test_enable_creates_a_schedule_at_the_base_cadence(
        self, service: str
    ) -> None:
        uow = _uow_with()
        uow.get_schedule_repository().get_for_target = AsyncMock(return_value=None)
        with _run_with(uow), patch.object(play_poll_policy, "notify_schedule_changed"):
            await play_poll_policy.enable_play_polling("u1", service)

        created = uow.get_schedule_repository().create.await_args.args[0]
        assert created.sync_target == f"{service}:plays"
        assert created.interval_minutes == BASE_INTERVAL_SECONDS // 60
        assert created.status == "enabled"

    async def test_enable_wakes_a_parked_scheduler(self, service: str) -> None:
        # A newly-enabled schedule is due immediately; without the signal the
        # loop sleeps out its current interval before noticing.
        uow = _uow_with()
        uow.get_schedule_repository().get_for_target = AsyncMock(return_value=None)
        with (
            _run_with(uow),
            patch.object(play_poll_policy, "notify_schedule_changed") as m_notify,
        ):
            await play_poll_policy.enable_play_polling("u1", service)

        m_notify.assert_called_once()

    async def test_enable_force_enables_and_resets_an_existing_row(
        self, service: str
    ) -> None:
        """Re-consent is explicit intent, and stale backoff is untrustworthy.

        A user who disabled polling and then deliberately re-granted the scope
        wants it on; and an account that has been silent for weeks carries a
        stretched interval that should not survive the reconnect.
        """
        existing = Schedule(
            user_id="u1",
            sync_target=f"{service}:plays",
            interval_minutes=1440,
            status="disabled",
        )
        uow = _uow_with()
        uow.get_schedule_repository().get_for_target = AsyncMock(return_value=existing)
        with _run_with(uow), patch.object(play_poll_policy, "notify_schedule_changed"):
            await play_poll_policy.enable_play_polling("u1", service)

        updated = uow.get_schedule_repository().update_schedule.await_args.args[0]
        assert updated.id == existing.id
        assert updated.status == "enabled"
        assert updated.interval_minutes == BASE_INTERVAL_SECONDS // 60

    async def test_disable_preserves_the_row_and_its_history(
        self, service: str
    ) -> None:
        existing = Schedule(
            user_id="u1",
            sync_target=f"{service}:plays",
            interval_minutes=120,
            status="enabled",
        )
        uow = _uow_with()
        uow.get_schedule_repository().get_for_target = AsyncMock(return_value=existing)
        with _run_with(uow):
            await play_poll_policy.disable_play_polling("u1", service)

        updated = uow.get_schedule_repository().update_schedule.await_args.args[0]
        assert updated.status == "disabled"
        # Disabled, not deleted — a later reconnect resumes the same row.
        assert updated.id == existing.id
        assert updated.interval_minutes == 120
        uow.get_schedule_repository().delete_for_user.assert_not_awaited()

    async def test_disable_tolerates_a_missing_row(self, service: str) -> None:
        uow = _uow_with()
        uow.get_schedule_repository().get_for_target = AsyncMock(return_value=None)
        with _run_with(uow):
            await play_poll_policy.disable_play_polling("u1", service)

        uow.get_schedule_repository().update_schedule.assert_not_awaited()


class TestAuthHooks:
    """Never-raise wrappers: a scheduling side effect must not fail an auth flow."""

    async def test_a_grant_with_the_scope_enables_polling(self, service: str) -> None:
        with (
            _run_with(_uow_with()),
            patch.object(
                play_poll_policy, "enable_play_polling", AsyncMock()
            ) as m_enable,
        ):
            await play_poll_policy.sync_play_polling_after_auth("u1", service)
        m_enable.assert_awaited_once_with("u1", service)

    async def test_a_grant_without_the_scope_does_nothing(self, service: str) -> None:
        with (
            _run_with(_uow_with(usable=False)),
            patch.object(
                play_poll_policy, "enable_play_polling", AsyncMock()
            ) as m_enable,
        ):
            await play_poll_policy.sync_play_polling_after_auth("u1", service)
        m_enable.assert_not_awaited()

    async def test_a_failure_never_breaks_the_auth_flow(self, service: str) -> None:
        # The user has just authorised successfully. Failing that over a
        # scheduling side effect is strictly worse than not polling.
        with (
            _run_with(_uow_with()),
            patch.object(
                play_poll_policy,
                "enable_play_polling",
                AsyncMock(side_effect=RuntimeError("db down")),
            ),
        ):
            await play_poll_policy.sync_play_polling_after_auth("u1", service)

    async def test_a_disconnect_forgets_the_last_poll_of_a_feed_without_times(
        self, service: str
    ) -> None:
        """The next sign-in can be for another account, whose songs would all look
        new. Spotify says when each was played, so its cursor still holds."""
        uow = _uow_with()
        uow.get_checkpoint_repository().get_sync_checkpoint = AsyncMock(
            return_value=_checkpoint(service, cursor="c1", last_timestamp=_NOW)
        )
        with _run_with(uow):
            await play_poll_policy.stop_play_polling_after_disconnect("u1", service)

        saved = uow.get_checkpoint_repository().save_sync_checkpoint
        if service == "apple":
            [stored] = saved.await_args.args
            assert (stored.cursor, stored.last_timestamp) == (None, _NOW)
        else:
            saved.assert_not_awaited()

    async def test_a_failure_never_breaks_the_disconnect_flow(
        self, service: str
    ) -> None:
        with patch.object(
            play_poll_policy,
            "disable_play_polling",
            AsyncMock(side_effect=RuntimeError("db down")),
        ):
            await play_poll_policy.stop_play_polling_after_disconnect("u1", service)


class TestIngestedMetricNaming:
    """Regression: the backoff must read the metric production actually emits.

    ``_counts`` read ``imported``, which the two-phase orchestrator never emits
    — it renames that metric to ``connector_plays`` when combining phases. Every
    productive poll therefore reported 0 ingested and the interval doubled while
    the user was mid-session, the exact inverse of the control law. The live
    acceptance poll missed it because a saturated window (50/50) short-circuits
    into the ``saturated`` branch without consulting the count at all.
    """

    @staticmethod
    def _combined(raw: int, connector_plays: int) -> OperationResult:
        r = OperationResult(operation_name="import")
        r.summary_metrics.add("raw_plays", raw, "Raw Plays Found", significance=0)
        r.summary_metrics.add(
            "connector_plays",
            connector_plays,
            "Connector Plays Ingested",
            significance=1,
        )
        return r

    def test_reads_connector_plays_from_the_two_phase_shape(self) -> None:
        assert play_poll_policy._counts(self._combined(12, 12)) == (12, 12)

    def test_still_reads_imported_from_a_single_phase_shape(self) -> None:
        # domain/results.create_import_result emits `imported`; a future
        # single-phase channel must not silently report zero.
        r = OperationResult(operation_name="import")
        r.summary_metrics.add("raw_plays", 4, "Raw Plays Found", significance=0)
        r.summary_metrics.add("imported", 4, "Track Plays Created", significance=1)
        assert play_poll_policy._counts(r) == (4, 4)

    def test_a_non_result_return_carries_no_counts(self) -> None:
        assert play_poll_policy._counts(None) == (0, 0)

    async def test_an_ordinary_productive_poll_resets_to_base(self) -> None:
        """The scenario the bug broke: 12 new plays, well under near-full.

        Before the fix this took the empty branch and stretched toward the cap
        while the user was actively listening.
        """
        uow = _uow_with()
        outcome = TestFinishPoll._outcome(
            "spotify", succeeded=True, result=self._combined(12, 12)
        )
        with _run_with(uow):
            await finish_poll(outcome)

        kwargs = uow.get_schedule_repository().set_poll_interval.await_args.kwargs
        assert kwargs["interval_minutes"] == BASE_INTERVAL_SECONDS // 60
