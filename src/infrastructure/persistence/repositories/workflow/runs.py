"""Workflow run repository for execution history persistence."""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy import func, literal, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from src.config import get_logger
from src.config.constants import WorkflowConstants
from src.domain.entities.activity import (
    WORKFLOW_RUN_OPERATION_TYPE,
    WORKFLOW_RUN_STATUS,
    ActivityEntry,
    WorkflowRunRef,
)
from src.domain.entities.operation_run import OperationRun, OperationStatus
from src.domain.entities.workflow import RunStatus, WorkflowRun, WorkflowRunNode
from src.domain.exceptions import NotFoundError, WorkflowAlreadyRunningError
from src.infrastructure.persistence.database.models import (
    DBWorkflow,
    DBWorkflowRun,
    DBWorkflowRunNode,
)
from src.infrastructure.persistence.repositories.base_repo import rows_affected
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.workflow.run_mapper import (
    WorkflowRunMapper,
)

logger = get_logger(__name__)

_ACTIVE_RUN_CONSTRAINT = "uq_workflow_runs_active"


def _is_active_run_conflict(exc: IntegrityError) -> bool:
    """True if ``exc`` is the active-run partial unique index violation.

    Matches by constraint name (psycopg ``diag.constraint_name``) and falls back
    to a name-in-message check. Deliberately narrow so a different unique
    conflict on the same table (e.g. ``operation_id``) is NOT misreported as a
    concurrency conflict and still surfaces as a real integrity error.
    """
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    constraint: object = getattr(diag, "constraint_name", None)
    if isinstance(constraint, str):
        return constraint == _ACTIVE_RUN_CONSTRAINT
    return _ACTIVE_RUN_CONSTRAINT in str(getattr(exc, "orig", None) or exc)


def _to_activity(
    db_run: DBWorkflowRun, workflow_name: str, user_id: str
) -> ActivityEntry:
    """Show a workflow run in the words of an operation run."""
    return ActivityEntry(
        run=OperationRun(
            id=db_run.id,
            user_id=user_id,
            operation_type=WORKFLOW_RUN_OPERATION_TYPE,
            operation_id=db_run.operation_id,
            started_at=db_run.created_at,
            ended_at=db_run.completed_at,
            status=WORKFLOW_RUN_STATUS[cast("RunStatus", db_run.status)],
            counts=(
                {}
                if db_run.output_track_count is None
                else {"output_track_count": db_run.output_track_count}
            ),
            issues=[{"message": db_run.error_message}] if db_run.error_message else [],
            triggered_by_schedule_id=db_run.triggered_by_schedule_id,
            initiated_by="schedule" if db_run.triggered_by_schedule_id else "manual",
        ),
        workflow=WorkflowRunRef(
            workflow_id=db_run.workflow_id,
            name=workflow_name,
            run_number=db_run.run_number,
        ),
    )


class WorkflowRunRepository:
    """Manages workflow run persistence with node-level execution records."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.mapper = WorkflowRunMapper()

    @db_operation("create_run")
    async def create_run(self, run: WorkflowRun) -> WorkflowRun:
        """Persist a new workflow run with optional pre-created node records.

        The first flush inserts the run row, where the ``uq_workflow_runs_active``
        partial unique index enforces the one-active-run-per-workflow guard. A
        collision there means a concurrent run already holds the slot (possibly
        on another instance) → ``WorkflowAlreadyRunningError`` (409). Any other
        integrity error re-raises unchanged.
        """
        db_run = self.mapper.to_db(run)
        # Per-workflow run number = MAX+1. Safe without its own unique index: the
        # active-run guard below serializes concurrent creates for one workflow,
        # so two runs can't claim the same number (the loser 409s before commit).
        db_run.run_number = await self._next_run_number(run.workflow_id)
        self.session.add(db_run)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            if _is_active_run_conflict(exc):
                raise WorkflowAlreadyRunningError(str(run.workflow_id)) from exc
            raise

        # Add node records if provided
        for node in run.nodes:
            db_node = self.mapper.node_to_db(node, run_id=db_run.id)
            self.session.add(db_node)

        await self.session.flush()
        await self.session.refresh(db_run, attribute_names=["nodes"])
        return self.mapper.to_domain(db_run, include_nodes=True)

    async def _next_run_number(self, workflow_id: UUID) -> int:
        """The next per-workflow run number (``MAX(run_number)+1``, 1 for the first)."""
        stmt = select(func.coalesce(func.max(DBWorkflowRun.run_number), 0) + 1).where(
            DBWorkflowRun.workflow_id == workflow_id
        )
        return (await self.session.execute(stmt)).scalar_one()

    @db_operation("bump_heartbeat")
    async def bump_heartbeat(self, run_id: UUID) -> None:
        """Set ``heartbeat_at = now()`` for a run.

        Called periodically by the workflow's heartbeat ticker so the sweeper
        can distinguish active runs from orphans. Silently no-ops if the row
        is missing — heartbeats can race with completion.
        """
        await self.session.execute(
            update(DBWorkflowRun)
            .where(DBWorkflowRun.id == run_id)
            .values(heartbeat_at=datetime.now(UTC))
        )

    @db_operation("list_stalled_runs")
    async def list_stalled_runs(
        self, *, stale_threshold_seconds: int, limit: int | None = None
    ) -> list[WorkflowRun]:
        """Find runs whose heartbeat has gone silent past the threshold.

        Returns rows where ``status='running'`` AND either:
        - ``heartbeat_at IS NULL AND started_at < now() - threshold`` — cold-start
          hang: the workflow runner never began executing tasks.
        - ``heartbeat_at < now() - threshold`` — stalled mid-execution.

        Callers distinguish the two cases by checking ``run.heartbeat_at`` to
        produce appropriate ``error_message`` text. ``limit`` caps the rows
        returned per call (oldest-first) so one sweep cycle stays bounded under
        a large backlog.
        """
        threshold = datetime.now(UTC) - timedelta(seconds=stale_threshold_seconds)
        stmt = (
            select(DBWorkflowRun)
            .where(
                DBWorkflowRun.status == WorkflowConstants.RUN_STATUS_RUNNING,
                DBWorkflowRun.started_at < threshold,
                or_(
                    DBWorkflowRun.heartbeat_at.is_(None),
                    DBWorkflowRun.heartbeat_at < threshold,
                ),
            )
            .order_by(DBWorkflowRun.started_at.asc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await self.session.execute(stmt)
        db_runs = list(result.scalars().all())
        return [
            self.mapper.to_domain(r, include_nodes=False, include_definition=False)
            for r in db_runs
        ]

    @db_operation("update_run_status")
    async def update_run_status(
        self,
        run_id: UUID,
        status: RunStatus,
        *,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
        duration_ms: int | None = None,
        output_track_count: int | None = None,
        output_playlist_id: UUID | None = None,
        output_tracks: list[dict[str, object]] | None = None,
        error_message: str | None = None,
    ) -> bool:
        """Update run status and optional completion fields.

        Returns ``True`` when a row was actually transitioned, ``False`` when a
        guarded terminal write was a silent no-op (the row was already terminal —
        a lost first-writer-wins race). Counting callers (the sweeper) use this
        to avoid over-reporting; most callers ignore the return.
        """
        values: dict[str, object] = {
            "status": status,
            "updated_at": datetime.now(UTC),
        }
        if started_at is not None:
            values["started_at"] = started_at
        if completed_at is not None:
            values["completed_at"] = completed_at
        if duration_ms is not None:
            values["duration_ms"] = duration_ms
        if output_track_count is not None:
            values["output_track_count"] = output_track_count
        if output_playlist_id is not None:
            values["output_playlist_id"] = output_playlist_id
        if output_tracks is not None:
            values["output_tracks"] = output_tracks
        if error_message is not None:
            values["error_message"] = error_message

        # First-writer-wins guard on terminal writes. The completion path, the
        # SIGTERM/reload handler, and the sweeper can all race to record an
        # outcome on the same row; without a guard the last writer wins and
        # leaves self-contradictory duration_ms/error_message. Guarding terminal
        # writes with ``status NOT IN (terminal set)`` lets the first terminal
        # write win and makes every later one a silent no-op (mirrors Prefect's
        # HandleFlowTerminalStateTransitions). Same conditional-UPDATE /
        # rowcount==0 idiom as playlist/links.py and track/core.py.
        stmt = update(DBWorkflowRun).where(DBWorkflowRun.id == run_id)
        if status in WorkflowConstants.RUN_STATUSES_TERMINAL:
            stmt = stmt.where(
                DBWorkflowRun.status.notin_(WorkflowConstants.RUN_STATUSES_TERMINAL)
            )
            # A lost terminal race (row already terminal) and a missing row both
            # surface as rowcount==0 here; both are acceptable no-ops for a
            # terminal write, so do not raise — the run already has an outcome.
            # Report whether this write won, so the sweeper counts only real
            # transitions (rowcount==0 → False).
            result = await self.session.execute(stmt.values(**values))
            return rows_affected(result) > 0

        # Non-terminal write (e.g. pending → running): a missing row is a real
        # error, so keep the strict not-found semantics.
        result = await self.session.execute(stmt.values(**values))
        if rows_affected(result) == 0:
            raise NotFoundError(f"Workflow run {run_id} not found")
        return True

    @db_operation("save_node_record")
    async def save_node_record(self, node: WorkflowRunNode) -> WorkflowRunNode:
        """Persist a new node execution record."""
        db_node = self.mapper.node_to_db(node, run_id=node.run_id)
        self.session.add(db_node)
        await self.session.flush()
        await self.session.refresh(db_node)
        return self.mapper.node_to_domain(db_node)

    @db_operation("update_node_status")
    async def update_node_status(
        self,
        run_id: UUID,
        node_id: str,
        status: RunStatus,
        *,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
        duration_ms: int | None = None,
        input_track_count: int | None = None,
        output_track_count: int | None = None,
        error_message: str | None = None,
        node_details: dict[str, object] | None = None,
    ) -> None:
        """Update a node's status and execution metrics."""
        values: dict[str, object] = {"status": status}
        if started_at is not None:
            values["started_at"] = started_at
        if completed_at is not None:
            values["completed_at"] = completed_at
        if duration_ms is not None:
            values["duration_ms"] = duration_ms
        if input_track_count is not None:
            values["input_track_count"] = input_track_count
        if output_track_count is not None:
            values["output_track_count"] = output_track_count
        if error_message is not None:
            values["error_message"] = error_message
        if node_details is not None:
            values["node_details"] = node_details

        result = await self.session.execute(
            update(DBWorkflowRunNode)
            .where(
                DBWorkflowRunNode.run_id == run_id,
                DBWorkflowRunNode.node_id == node_id,
            )
            .values(**values)
        )
        if rows_affected(result) == 0:
            raise NotFoundError(f"Node '{node_id}' not found in run {run_id}")

    @db_operation("get_runs_for_workflow")
    async def get_runs_for_workflow(
        self, workflow_id: UUID, limit: int = 20, offset: int = 0
    ) -> tuple[list[WorkflowRun], int]:
        """List runs for a workflow (without nodes) with total count."""
        # Count
        count_result = await self.session.execute(
            select(func.count(DBWorkflowRun.id)).where(
                DBWorkflowRun.workflow_id == workflow_id
            )
        )
        total = count_result.scalar_one()

        # Fetch page (no nodes — summary list)
        stmt = (
            select(DBWorkflowRun)
            .where(DBWorkflowRun.workflow_id == workflow_id)
            .order_by(DBWorkflowRun.created_at.desc(), DBWorkflowRun.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(stmt)
        db_runs = list(result.scalars().all())
        runs = [
            self.mapper.to_domain(r, include_nodes=False, include_definition=False)
            for r in db_runs
        ]
        return runs, total

    @db_operation("get_active_runs_for_user")
    async def get_active_runs_for_user(
        self, user_id: str, limit: int = 50, offset: int = 0
    ) -> tuple[list[WorkflowRun], int]:
        """List the user's in-flight (pending/running) runs across all workflows.

        Cross-instance truth rebuilt from the DB — the app-global "what's running
        now" source for the workflow detail page's reconnection and a future
        sidebar indicator. User scoping is enforced by the JOIN to ``workflows``;
        the ``RUN_STATUSES_ACTIVE`` filter matches the ``uq_workflow_runs_active``
        partial unique index (so at most one active run per workflow).
        """
        active = WorkflowConstants.RUN_STATUSES_ACTIVE
        scope = (
            DBWorkflow.user_id == user_id,
            DBWorkflowRun.status.in_(active),
        )

        count_result = await self.session.execute(
            select(func.count(DBWorkflowRun.id))
            .join(DBWorkflow, DBWorkflowRun.workflow_id == DBWorkflow.id)
            .where(*scope)
        )
        total = count_result.scalar_one()

        stmt = (
            select(DBWorkflowRun)
            .join(DBWorkflow, DBWorkflowRun.workflow_id == DBWorkflow.id)
            .where(*scope)
            .order_by(DBWorkflowRun.created_at.desc(), DBWorkflowRun.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(stmt)
        db_runs = list(result.scalars().all())
        runs = [
            self.mapper.to_domain(r, include_nodes=False, include_definition=False)
            for r in db_runs
        ]
        return runs, total

    @db_operation("list_activity_for_user")
    async def list_activity_for_user(
        self,
        *,
        user_id: str,
        limit: int,
        after_started_at: datetime | None = None,
        after_id: UUID | None = None,
        status: OperationStatus | None = None,
        operation_id: str | None = None,
    ) -> tuple[list[ActivityEntry], tuple[object, UUID] | None]:
        """List the user's runs newest-first as activity, keyset-paginated.

        The definition and the output tracks stay unread: they are large, and
        activity shows neither. The JOIN to ``workflows`` scopes the runs to the
        user.
        """
        stmt = (
            select(DBWorkflowRun, DBWorkflow.name)
            .join(DBWorkflow, DBWorkflowRun.workflow_id == DBWorkflow.id)
            .where(DBWorkflow.user_id == user_id)
            .options(
                defer(DBWorkflowRun.definition_snapshot),
                defer(DBWorkflowRun.output_tracks),
            )
            .order_by(DBWorkflowRun.created_at.desc(), DBWorkflowRun.id.desc())
            .limit(limit + 1)
        )
        if status is not None:
            stmt = stmt.where(
                DBWorkflowRun.status.in_([
                    own for own, shown in WORKFLOW_RUN_STATUS.items() if shown == status
                ])
            )
        if operation_id is not None:
            stmt = stmt.where(DBWorkflowRun.operation_id == operation_id)
        if after_started_at is not None and after_id is not None:
            stmt = stmt.where(
                tuple_(DBWorkflowRun.created_at, DBWorkflowRun.id)
                < tuple_(literal(after_started_at), literal(after_id))
            )
        rows = (await self.session.execute(stmt)).all()
        entries = [_to_activity(run, name, user_id) for run, name in rows[:limit]]
        if len(rows) <= limit or not entries:
            return entries, None
        last = entries[-1].run
        return entries, (last.started_at, last.id)

    @db_operation("get_run_by_id")
    async def get_run_by_id(self, run_id: UUID) -> WorkflowRun:
        """Get a single run with all node records loaded."""
        stmt = (
            select(DBWorkflowRun)
            .where(DBWorkflowRun.id == run_id)
            .options(selectinload(DBWorkflowRun.nodes))
        )
        result = await self.session.execute(stmt)
        db_run = result.scalar_one_or_none()
        if db_run is None:
            raise NotFoundError(f"Workflow run {run_id} not found")
        return self.mapper.to_domain(db_run, include_nodes=True)

    @db_operation("get_run_by_operation_id")
    async def get_run_by_operation_id(self, operation_id: str) -> WorkflowRun | None:
        """Resolve an SSE operation_id to its run row, or None if unknown.

        Returns None (not raising) when the operation_id has no matching
        row — the snapshot endpoint maps that to a 404. Pre-migration
        rows have NULL operation_id so they never match.
        """
        stmt = (
            select(DBWorkflowRun)
            .where(DBWorkflowRun.operation_id == operation_id)
            .options(selectinload(DBWorkflowRun.nodes))
        )
        result = await self.session.execute(stmt)
        db_run = result.scalar_one_or_none()
        if db_run is None:
            return None
        return self.mapper.to_domain(db_run, include_nodes=True)

    @db_operation("get_latest_run_for_workflow")
    async def get_latest_run_for_workflow(
        self, workflow_id: UUID
    ) -> WorkflowRun | None:
        """Get the most recent run for a workflow, or None."""
        stmt = (
            select(DBWorkflowRun)
            .where(DBWorkflowRun.workflow_id == workflow_id)
            .order_by(DBWorkflowRun.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        db_run = result.scalar_one_or_none()
        if db_run is None:
            return None
        return self.mapper.to_domain(
            db_run, include_nodes=False, include_definition=False
        )

    @db_operation("get_run_summaries_for_workflows")
    async def get_run_summaries_for_workflows(
        self, workflow_ids: list[UUID]
    ) -> tuple[dict[UUID, WorkflowRun], dict[UUID, int]]:
        """Latest run and completed-run count per workflow, in ONE round trip.

        Returns ``(latest_runs, completed_counts)``. Both feed the same list-page
        row and both group ``workflow_runs`` by ``workflow_id`` over the same ID
        list, so they ride one query: ``row_number()`` picks the newest run and a
        ``count(*) FILTER (WHERE status = 'completed')`` window carries the tally
        on that same row. Two statements meant two network round trips on every
        workflow list, detail, save, and version revert — which against a
        serverless database is the part that actually costs.

        Only ``completed`` runs are counted: the column answers "how many times
        did this produce a result", so failed/cancelled/crashed attempts are
        excluded. Workflows with no completed runs are absent from the count map;
        callers treat a missing key as zero.

        Takes no ``user_id`` — the caller must pass IDs already scoped to the
        acting user.
        """
        if not workflow_ids:
            return {}, {}

        # Rank runs per workflow by created_at desc …
        row_number = (
            func
            .row_number()
            .over(
                partition_by=DBWorkflowRun.workflow_id,
                order_by=DBWorkflowRun.created_at.desc(),
            )
            .label("rn")
        )
        # … and tally the completed ones across the whole partition, so the value
        # is already correct on whichever row row_number picks.
        completed_count = (
            func
            .count()
            .filter(DBWorkflowRun.status == WorkflowConstants.RUN_STATUS_COMPLETED)
            .over(partition_by=DBWorkflowRun.workflow_id)
            .label("completed_count")
        )
        subq = (
            select(DBWorkflowRun, row_number, completed_count)
            .where(DBWorkflowRun.workflow_id.in_(workflow_ids))
            .subquery()
        )
        stmt = select(DBWorkflowRun, subq.c.completed_count).join(
            subq,
            (DBWorkflowRun.id == subq.c.id) & (subq.c.rn == 1),
        )
        rows = (await self.session.execute(stmt)).all()

        latest: dict[UUID, WorkflowRun] = {}
        counts: dict[UUID, int] = {}
        for row in rows:
            db_run = row[0]
            # Subquery columns are typed Any; the cast keeps Any out of counts.
            completed = cast(int, row[1])
            latest[db_run.workflow_id] = self.mapper.to_domain(
                db_run, include_nodes=False, include_definition=False
            )
            # Absent rather than zero, preserving the previous GROUP BY contract.
            if completed:
                counts[db_run.workflow_id] = completed
        return latest, counts
