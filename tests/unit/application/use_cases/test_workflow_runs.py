"""Unit tests for workflow run use cases.

Tests RunWorkflowUseCase (create pending run), ListWorkflowRunsUseCase,
GetWorkflowRunUseCase, GetLatestWorkflowRunsUseCase, and
ExecuteWorkflowRunUseCase lifecycle, exception handling, and correlation context.
"""

import asyncio
from asyncio import CancelledError
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from src.application.use_cases.workflow_runs import (
    ExecuteWorkflowRunUseCase,
    GetLatestWorkflowRunsCommand,
    GetLatestWorkflowRunsUseCase,
    GetWorkflowRunCommand,
    GetWorkflowRunUseCase,
    ListWorkflowRunsCommand,
    ListWorkflowRunsUseCase,
    RunWorkflowCommand,
    RunWorkflowUseCase,
    serialize_output_tracks,
)
from src.domain.entities.workflow import WorkflowRun
from src.domain.exceptions import (
    NotFoundError,
    OptimisticLockError,
    WorkflowAlreadyRunningError,
)
from tests.fixtures import make_mock_uow, make_tracks, make_workflow, make_workflow_def


class _SteppingClock:
    """Stand-in for the timer's ``datetime``: each ``now()`` is 250 ms later."""

    def __init__(self) -> None:
        self._now = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self, tz=None):
        current = self._now
        self._now += timedelta(milliseconds=250)
        return current


@contextmanager
def _patch_execute_deps(
    *, mock_run_return=None, mock_run_side_effect=None, observer_persist_failures=0
):
    """Patch the dependencies that ExecuteWorkflowRunUseCase imports at call time.

    Yields (mock_logger, mock_run_workflow, mock_observer) for test assertions.
    """
    mock_observer = MagicMock()
    mock_observer.persist_failure_count = observer_persist_failures

    with (
        patch("src.application.use_cases.workflow_runs.logger") as mock_logger,
        patch("src.application.services.progress_broker.get_progress_broker"),
        patch(
            "src.application.workflows.engine.observers.RunHistoryObserver",
            return_value=mock_observer,
        ),
        patch(
            "src.application.workflows.engine.executor.run_workflow",
            new_callable=AsyncMock,
        ) as mock_run,
        patch(
            "src.application.services.play_freshness.wait_for_fresh_plays",
            new_callable=AsyncMock,
        ),
    ):
        mock_logger.bind.return_value = mock_logger

        if mock_run_side_effect is not None:
            mock_run.side_effect = mock_run_side_effect
        elif mock_run_return is not None:
            mock_run.return_value = mock_run_return
        else:
            mock_run.return_value = MagicMock(tracks=[], metrics={})

        yield mock_logger, mock_run, mock_observer


class TestRunWorkflowUseCase:
    """RunWorkflowUseCase creates a PENDING run record."""

    @pytest.fixture
    def workflow(self):
        return make_workflow(id=1)

    async def test_creates_pending_run(self, workflow) -> None:
        run_repo = AsyncMock()
        run_repo.create_run.side_effect = lambda r: WorkflowRun(
            id=42,
            workflow_id=r.workflow_id,
            status=r.status,
            definition_snapshot=r.definition_snapshot,
            nodes=r.nodes,
        )
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = workflow
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)

        result = await RunWorkflowUseCase().execute(
            RunWorkflowCommand(user_id="test-user", workflow_id=1), uow
        )

        assert result.run_id == 42
        assert result.workflow is workflow

        # Verify run was created with correct structure
        created_run = run_repo.create_run.call_args[0][0]
        assert created_run.status == "pending"
        assert created_run.workflow_id == 1
        assert len(created_run.nodes) == len(workflow.definition.tasks)

    @pytest.mark.parametrize(("shown", "runs"), [(7, True), (6, False)])
    async def test_runs_only_the_version_that_was_asked_for(
        self, shown: int, runs: bool
    ) -> None:
        run_repo = AsyncMock()
        run_repo.create_run.side_effect = lambda r: r
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = make_workflow(
            id=1, definition_version=7
        )
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)
        command = RunWorkflowCommand(
            user_id="test-user", workflow_id=1, definition_version=shown
        )

        if runs:
            await RunWorkflowUseCase().execute(command, uow)
        else:
            with pytest.raises(OptimisticLockError):
                await RunWorkflowUseCase().execute(command, uow)

        assert run_repo.create_run.await_count == runs

    async def test_copies_definition_version_to_run(self) -> None:
        """Run record captures the workflow's current definition_version."""
        workflow = make_workflow(id=1, definition_version=7)
        run_repo = AsyncMock()
        run_repo.create_run.side_effect = lambda r: WorkflowRun(
            id=42,
            workflow_id=r.workflow_id,
            status=r.status,
            definition_snapshot=r.definition_snapshot,
            definition_version=r.definition_version,
            nodes=r.nodes,
        )
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = workflow
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)

        result = await RunWorkflowUseCase().execute(
            RunWorkflowCommand(user_id="test-user", workflow_id=1), uow
        )

        assert result.run_id == 42
        created_run = run_repo.create_run.call_args[0][0]
        assert created_run.definition_version == 7

    async def test_rejects_already_running(self, workflow) -> None:
        """A concurrent active run trips the DB guard in create_run, which the
        use case surfaces as WorkflowAlreadyRunningError (→ 409)."""
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = workflow
        run_repo = AsyncMock()
        run_repo.create_run.side_effect = WorkflowAlreadyRunningError("1")
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)

        with pytest.raises(WorkflowAlreadyRunningError):
            await RunWorkflowUseCase().execute(
                RunWorkflowCommand(user_id="test-user", workflow_id=1), uow
            )

    async def test_workflow_not_found(self) -> None:
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.side_effect = NotFoundError("not found")
        uow = make_mock_uow(workflow_repo=wf_repo)

        with pytest.raises(NotFoundError):
            await RunWorkflowUseCase().execute(
                RunWorkflowCommand(user_id="test-user", workflow_id=999), uow
            )


class TestListWorkflowRunsUseCase:
    """ListWorkflowRunsUseCase returns paginated run list."""

    async def test_returns_runs(self) -> None:
        workflow = make_workflow(id=1)
        runs = [
            WorkflowRun(id=1, workflow_id=1, status="completed"),
            WorkflowRun(id=2, workflow_id=1, status="pending"),
        ]
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = workflow
        run_repo = AsyncMock()
        run_repo.get_runs_for_workflow.return_value = (runs, 2)
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)

        result = await ListWorkflowRunsUseCase().execute(
            ListWorkflowRunsCommand(user_id="test-user", workflow_id=1), uow
        )

        assert result.total_count == 2
        assert len(result.runs) == 2
        assert result.runs[0].status == "completed"

    async def test_workflow_not_found(self) -> None:
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.side_effect = NotFoundError("not found")
        uow = make_mock_uow(workflow_repo=wf_repo)

        with pytest.raises(NotFoundError):
            await ListWorkflowRunsUseCase().execute(
                ListWorkflowRunsCommand(user_id="test-user", workflow_id=999), uow
            )


class TestGetWorkflowRunUseCase:
    """GetWorkflowRunUseCase returns a run with nodes."""

    async def test_returns_run(self) -> None:
        workflow = make_workflow(id=1)
        run = WorkflowRun(id=5, workflow_id=1, status="completed")
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = workflow
        run_repo = AsyncMock()
        run_repo.get_run_by_id.return_value = run
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)

        result = await GetWorkflowRunUseCase().execute(
            GetWorkflowRunCommand(user_id="test-user", workflow_id=1, run_id=5), uow
        )

        assert result.run.id == 5
        assert result.run.status == "completed"

    async def test_run_not_found(self) -> None:
        workflow = make_workflow(id=1)
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = workflow
        run_repo = AsyncMock()
        run_repo.get_run_by_id.side_effect = NotFoundError("not found")
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)

        with pytest.raises(NotFoundError):
            await GetWorkflowRunUseCase().execute(
                GetWorkflowRunCommand(user_id="test-user", workflow_id=1, run_id=999),
                uow,
            )

    async def test_run_belongs_to_wrong_workflow(self) -> None:
        """Prevents accessing run 5 of workflow 2 via /workflows/1/runs/5."""
        workflow = make_workflow(id=1)
        run = WorkflowRun(id=5, workflow_id=2, status="completed")
        wf_repo = AsyncMock()
        wf_repo.get_workflow_by_id.return_value = workflow
        run_repo = AsyncMock()
        run_repo.get_run_by_id.return_value = run
        uow = make_mock_uow(workflow_repo=wf_repo, workflow_run_repo=run_repo)

        with pytest.raises(NotFoundError, match="does not belong"):
            await GetWorkflowRunUseCase().execute(
                GetWorkflowRunCommand(user_id="test-user", workflow_id=1, run_id=5), uow
            )


class TestGetLatestWorkflowRunsUseCase:
    """GetLatestWorkflowRunsUseCase batch-fetches latest runs."""

    async def test_returns_latest_runs_and_counts_in_one_call(self) -> None:
        # Both maps come from a single repository call — the list page needs them
        # together, and two calls meant two round trips on every workflow read.
        run_a = WorkflowRun(id=10, workflow_id=1, status="completed")
        run_b = WorkflowRun(id=20, workflow_id=2, status="pending")
        run_repo = AsyncMock()
        run_repo.get_run_summaries_for_workflows.return_value = (
            {1: run_a, 2: run_b},
            {1: 3},
        )
        uow = make_mock_uow(workflow_run_repo=run_repo)

        command = GetLatestWorkflowRunsCommand(user_id="test-user", workflow_ids=[1, 2])
        result = await GetLatestWorkflowRunsUseCase().execute(command, uow)

        assert len(result.latest_runs) == 2
        assert result.latest_runs[1].status == "completed"
        assert result.latest_runs[2].status == "pending"
        assert result.successful_run_counts == {1: 3}
        run_repo.get_run_summaries_for_workflows.assert_called_once_with([1, 2])


class TestSerializeOutputTracks:
    """serialize_output_tracks produces lightweight dicts for the run record."""

    def test_serializes_tracks_with_rank(self) -> None:
        tracks = make_tracks(count=3)
        result, columns = serialize_output_tracks(tracks)

        assert len(result) == 3
        assert result[0]["rank"] == 1
        assert result[1]["rank"] == 2
        assert result[2]["rank"] == 3
        assert result[0]["track_id"] == str(tracks[0].id)
        assert result[0]["title"] == tracks[0].title
        assert result[0]["artists"] == "Artist 1"
        assert columns == []

    def test_empty_list(self) -> None:
        result, columns = serialize_output_tracks([])
        assert result == []
        assert columns == []

    def test_includes_metrics_per_track(self) -> None:
        """Each track gets a metrics dict with values from the provided metrics."""
        tracks = make_tracks(count=2)
        metrics = {
            "playcount": {tracks[0].id: 42, tracks[1].id: 7},
            "popularity": {tracks[0].id: 80, tracks[1].id: 50},
        }
        result, columns = serialize_output_tracks(tracks, metrics=metrics)

        assert columns == ["playcount", "popularity"]
        assert result[0]["metrics"] == {"playcount": 42, "popularity": 80}
        assert result[1]["metrics"] == {"playcount": 7, "popularity": 50}

    def test_caps_at_max_columns(self) -> None:
        """Only the first five columns, alphabetically, are included."""
        tracks = make_tracks(count=1)
        metrics = {f"metric_{i}": {tracks[0].id: i} for i in range(10)}
        result, columns = serialize_output_tracks(tracks, metrics=metrics)

        expected = ["metric_0", "metric_1", "metric_2", "metric_3", "metric_4"]
        assert columns == expected
        assert list(result[0]["metrics"]) == expected

    def test_no_metrics_returns_empty(self) -> None:
        """Without metrics, no metrics key or columns are produced."""
        tracks = make_tracks(count=2)
        result, columns = serialize_output_tracks(tracks)

        assert columns == []
        assert "metrics" not in result[0]

    def test_metrics_sorted_alphabetically(self) -> None:
        """Metric columns are sorted alphabetically for deterministic order."""
        tracks = make_tracks(count=1)
        metrics = {
            "zebra": {tracks[0].id: 1},
            "alpha": {tracks[0].id: 2},
            "mid": {tracks[0].id: 3},
        }
        _, columns = serialize_output_tracks(tracks, metrics=metrics)

        assert columns == ["alpha", "mid", "zebra"]

    def test_missing_metric_for_track_uses_none(self) -> None:
        """Tracks missing a metric value get None for that column."""
        tracks = make_tracks(count=2)
        metrics = {"playcount": {tracks[0].id: 42}}  # track[1] has no entry
        result, _ = serialize_output_tracks(tracks, metrics=metrics)

        assert result[0]["metrics"]["playcount"] == 42
        assert result[1]["metrics"]["playcount"] is None

    def test_result_is_strict_json_serializable(self) -> None:
        """Values in output_tracks must be strict-JSON types so the dict can
        land in the ``workflow_runs.output_tracks`` JSONB column without
        crashing psycopg's default JSON adapter — which has no encoder for
        ``UUID`` or ``datetime``.
        """
        tracks = make_tracks(count=2)
        last_played = datetime(2020, 1, 1, 12, 0, tzinfo=UTC)
        metrics = {
            "playcount": {tracks[0].id: 42, tracks[1].id: 7},
            "last_played": {tracks[0].id: last_played, tracks[1].id: None},
        }
        result, _ = serialize_output_tracks(tracks, metrics=metrics)

        json.dumps(result)  # raises if any UUID/datetime leaked through

        assert result[0]["track_id"] == str(tracks[0].id)
        assert result[0]["metrics"]["last_played"] == last_played.isoformat()
        assert result[1]["metrics"]["last_played"] is None


class TestExecuteWorkflowRunUseCase:
    """ExecuteWorkflowRunUseCase lifecycle, exception handling, and diagnostics."""

    async def test_execute_updates_status_to_running_then_completed(
        self, monkeypatch
    ) -> None:
        """Happy path: RUNNING → COMPLETED with duration_ms + output_track_count + output_tracks."""
        monkeypatch.setattr(
            "src.application.utilities.timing.datetime", _SteppingClock()
        )
        workflow_def = make_workflow_def()
        mock_updater = AsyncMock()
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=mock_updater,
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        tracks = make_tracks(count=3)
        before = datetime.now(UTC)
        with _patch_execute_deps(mock_run_return=MagicMock(tracks=tracks, metrics={})):
            result = await use_case.execute(workflow_def, run_id=7)
        after = datetime.now(UTC)

        # First call: RUNNING with started_at
        assert mock_updater.call_count == 2
        running_call = mock_updater.call_args_list[0]
        started_at = running_call.kwargs["started_at"]
        assert running_call == call(7, "running", started_at=started_at)

        # Second call: COMPLETED with completed_at, duration_ms, output_track_count, output_tracks
        completed_call = mock_updater.call_args_list[1]
        assert completed_call.args[1] == "completed"
        # Timezone-aware wall-clock stamps, in order (a naive one fails to compare).
        assert before <= started_at <= completed_call.kwargs["completed_at"] <= after
        assert completed_call.kwargs["duration_ms"] == 250
        assert completed_call.kwargs["output_track_count"] == 3
        assert [t["rank"] for t in completed_call.kwargs["output_tracks"]] == [1, 2, 3]

        # Result object
        assert result.status == "completed"
        assert result.run_id == 7
        assert result.output_track_count == 3
        assert result.duration_ms == 250

    async def test_execute_handles_general_exception(self) -> None:
        """RuntimeError during execution → FAILED status with truncated message."""
        workflow_def = make_workflow_def()
        mock_updater = AsyncMock()
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=mock_updater,
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        with _patch_execute_deps() as (_logger, mock_run, _observer):
            mock_run.side_effect = RuntimeError("API timeout")
            result = await use_case.execute(workflow_def, run_id=10)

        # Status updater called: RUNNING, then FAILED
        assert mock_updater.call_count == 2
        failed_call = mock_updater.call_args_list[1]
        assert failed_call.args[1] == "failed"
        assert failed_call.kwargs["error_message"] == "API timeout"

        assert result.status == "failed"
        assert result.error_message == "API timeout"

    async def test_execute_truncates_long_error_message(self) -> None:
        """Error messages longer than 2000 characters are cut to 2000."""
        workflow_def = make_workflow_def()
        mock_updater = AsyncMock()
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=mock_updater,
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        long_msg = "x" * 2500
        with _patch_execute_deps() as (_logger, mock_run, _observer):
            mock_run.side_effect = RuntimeError(long_msg)
            result = await use_case.execute(workflow_def, run_id=11)

        # Capped at the 2000-character column budget; the run row gets the same text.
        assert len(result.error_message) == 2000
        assert result.error_message.startswith("x" * 1900)
        assert (
            mock_updater.call_args_list[1].kwargs["error_message"]
            == result.error_message
        )

    async def test_execute_handles_cancelled_error(self) -> None:
        """CancelledError (worker death/reload) → CRASHED, not FAILED, then re-raised.

        CancelledError means the worker was killed out from under the run — an
        operational event — so it records CRASHED (distinct from FAILED, which is
        reserved for the workflow's own logic raising).
        """
        workflow_def = make_workflow_def()
        mock_updater = AsyncMock()
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=mock_updater,
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        with _patch_execute_deps() as (_logger, mock_run, _observer):
            mock_run.side_effect = CancelledError()
            with pytest.raises(CancelledError):
                await use_case.execute(workflow_def, run_id=12)

        # Status updater called: RUNNING, then CRASHED with cancellation message
        assert mock_updater.call_count == 2
        crashed_call = mock_updater.call_args_list[1]
        assert crashed_call.args[1] == "crashed"
        assert (
            crashed_call.kwargs["error_message"]
            == "Cancelled by server (possible reload)"
        )

    async def test_execute_records_workflow_cancelled_error_as_cancelled(self) -> None:
        """WorkflowCancelledError (graceful shutdown) → CANCELLED.

        A cooperative between-node shutdown raises WorkflowCancelledError, a plain
        Exception. It must be caught before the generic ``except Exception`` and
        recorded CANCELLED — an orderly operational stop, distinct from a real
        asyncio CancelledError (→ CRASHED) or a logic failure (→ FAILED).
        """
        from src.application.workflows.engine.executor import WorkflowCancelledError

        workflow_def = make_workflow_def()
        mock_updater = AsyncMock()
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=mock_updater,
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        with _patch_execute_deps() as (_logger, mock_run, _observer):
            mock_run.side_effect = WorkflowCancelledError("Shutdown after 1/3 nodes")
            result = await use_case.execute(workflow_def, run_id=13)

        assert mock_updater.call_count == 2
        cancelled_call = mock_updater.call_args_list[1]
        assert cancelled_call.args[1] == "cancelled"
        assert result.status == "cancelled"

    async def test_execute_logs_when_status_update_fails_on_exception(self) -> None:
        """If both run_workflow and update_run_status fail, result is still returned."""
        workflow_def = make_workflow_def()
        mock_updater = AsyncMock()
        # First call (RUNNING) succeeds, second call (FAILED) raises
        mock_updater.side_effect = [None, RuntimeError("DB connection lost")]
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=mock_updater,
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        with _patch_execute_deps() as (mock_logger, mock_run, _observer):
            mock_run.side_effect = RuntimeError("API timeout")
            result = await use_case.execute(workflow_def, run_id=13)

        # Despite the double failure, a result is returned (not crashed)
        assert result.status == "failed"
        assert result.error_message == "API timeout"

        mock_logger.error.assert_any_call(
            "Failed to update run status to FAILED", exc_info=True
        )

    async def test_logging_context_binds_workflow_and_run_ids(self) -> None:
        """logging_context is called with workflow_id, workflow_name, run_id."""
        workflow_def = make_workflow_def(id="wf-ctx-test", name="Context Test")
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=AsyncMock(),
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        with (
            _patch_execute_deps() as (_mock_logger, _mock_run, _observer),
            patch(
                "src.application.use_cases.workflow_runs.logging_context"
            ) as mock_ctx,
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            await use_case.execute(workflow_def, run_id=99)

        mock_ctx.assert_called_once_with(
            workflow_id="wf-ctx-test",
            workflow_name="Context Test",
            run_id=99,
        )

    async def test_logs_observer_persist_failures(self) -> None:
        """Logs error when observer has persist_failure_count > 0."""
        workflow_def = make_workflow_def()
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=AsyncMock(),
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(),
        )

        with _patch_execute_deps(observer_persist_failures=2) as (
            mock_logger,
            _mock_run,
            _observer,
        ):
            await use_case.execute(workflow_def, run_id=42)

        mock_logger.error.assert_any_call(
            "Run history incomplete — DB persistence failures during execution",
            persist_failures=2,
        )


class TestExecuteWorkflowRunHeartbeat:
    """The run's liveness ticker, owned by the use case rather than its callers.

    It lived at the call sites until 2026-07-26, and only the API path ever
    started it — CLI and scheduled runs kept ``heartbeat_at IS NULL``, so the
    sweeper reaped them as crashed once they outlived the stale threshold while
    they were in fact still executing. Owning it here is what makes that
    impossible to forget, so these tests guard the ownership, not just the loop.
    """

    async def test_bumps_while_the_run_executes(self) -> None:
        workflow_def = make_workflow_def()
        bumps: list[object] = []

        async def record(run_id: object) -> None:
            bumps.append(run_id)

        async def _slow_run(*_args: object, **_kwargs: object) -> MagicMock:
            # Any real run awaits I/O; that yield is what lets the ticker run.
            # A run that never yields also never gets a heartbeat — deliberate,
            # since heartbeat_at IS NULL is how the sweeper spots a cold-start
            # hang, and it is harmless because a sub-threshold run is terminal
            # before the sweeper would look at it.
            await asyncio.sleep(0.02)
            return MagicMock(tracks=[], metrics={})

        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=AsyncMock(),
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(side_effect=record),
        )

        with _patch_execute_deps(mock_run_side_effect=_slow_run):
            await use_case.execute(workflow_def, run_id=7)

        assert bumps == [7]

    async def test_a_run_that_never_yields_records_no_heartbeat(self) -> None:
        # Pins the counterpart of the above: the sweeper's "cold-start hang"
        # classification depends on heartbeat_at staying NULL in this case.
        workflow_def = make_workflow_def()
        bumps: list[object] = []

        async def record(run_id: object) -> None:
            bumps.append(run_id)

        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=AsyncMock(),
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(side_effect=record),
        )

        with _patch_execute_deps():
            await use_case.execute(workflow_def, run_id=7)

        assert bumps == []

    async def test_ticker_stops_when_the_run_ends(self) -> None:
        workflow_def = make_workflow_def()
        bumps: list[object] = []

        async def record(run_id: object) -> None:
            bumps.append(run_id)

        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=AsyncMock(),
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(side_effect=record),
        )

        with _patch_execute_deps():
            await use_case.execute(workflow_def, run_id=7)

        settled = len(bumps)
        await asyncio.sleep(0.05)
        # A ticker outliving its run would keep writing to a terminal row — and,
        # since v0.10.2, keep Neon's compute awake indefinitely.
        assert len(bumps) == settled

    async def test_ticker_is_cancelled_even_when_the_run_raises(self) -> None:
        workflow_def = make_workflow_def()
        bumps: list[object] = []

        async def record(run_id: object) -> None:
            bumps.append(run_id)

        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=AsyncMock(),
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(side_effect=record),
        )

        with _patch_execute_deps(mock_run_side_effect=RuntimeError("boom")):
            await use_case.execute(workflow_def, run_id=7)

        settled = len(bumps)
        await asyncio.sleep(0.05)
        assert len(bumps) == settled

    async def test_a_failing_bump_does_not_fail_the_run(self) -> None:
        # The bumper suppresses its own errors, but the ticker must also survive
        # one that escapes — a heartbeat is diagnostics, not the run's business.
        workflow_def = make_workflow_def()
        use_case = ExecuteWorkflowRunUseCase(
            update_run_status=AsyncMock(),
            update_node_status=AsyncMock(),
            bump_heartbeat=AsyncMock(side_effect=RuntimeError("db down")),
        )

        with _patch_execute_deps():
            result = await use_case.execute(workflow_def, run_id=7)

        assert result.status == "completed"
