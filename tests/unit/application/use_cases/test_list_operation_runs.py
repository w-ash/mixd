"""Unit tests for ListOperationRunsUseCase.

Covers the cursor handshake with the repository: a page key becomes an
encoded cursor under ``OPERATION_RUN_SORT``, a cursor round-trips into the
``(after_started_at, after_id)`` keyset, and a cursor minted under another
sort key is refused (first page) instead of seeking from the wrong end. Covers
the merge with workflow runs too: one order, one page size, one cursor.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid7

import pytest

from src.application.pagination import PageCursor, decode_cursor, encode_cursor
from src.application.use_cases.list_operation_runs import (
    ListOperationRunsCommand,
    ListOperationRunsUseCase,
)
from src.domain.entities.activity import ActivityEntry, WorkflowRunRef
from tests.fixtures import (
    make_mock_uow,
    make_mock_workflow_run_repo,
    make_operation_run,
)


def _uow_with_runs(runs, next_key, workflow_entries=()):
    repo = AsyncMock()
    repo.list_for_user.return_value = (runs, next_key)
    uow = make_mock_uow(
        workflow_run_repo=make_mock_workflow_run_repo(
            list_activity_for_user=(list(workflow_entries), None)
        )
    )
    uow.get_operation_run_repository = lambda: repo
    return uow, repo


def _workflow_entry(started_at: datetime) -> ActivityEntry:
    return ActivityEntry(
        make_operation_run(operation_type="workflow_run", started_at=started_at),
        WorkflowRunRef(workflow_id=uuid7(), name="Morning mix", run_number=1),
    )


class TestListOperationRunsUseCase:
    @pytest.mark.asyncio
    async def test_next_key_encodes_cursor_under_the_run_sort(self):
        now = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
        runs = [
            make_operation_run(user_id="u1", started_at=now),
            make_operation_run(user_id="u1", started_at=now - timedelta(hours=1)),
        ]
        uow, _ = _uow_with_runs(runs, (runs[-1].started_at, runs[-1].id))

        result = await ListOperationRunsUseCase().execute(
            ListOperationRunsCommand(user_id="u1", limit=2), uow
        )

        assert [entry.run for entry in result.entries] == runs
        assert result.next_cursor is not None
        decoded = decode_cursor(result.next_cursor)
        assert decoded.sort_key == "started_at_desc"
        assert decoded.last_id == runs[-1].id

    @pytest.mark.asyncio
    async def test_cursor_round_trips_into_the_keyset(self):
        run = make_operation_run(
            user_id="u1", started_at=datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
        )
        uow, repo = _uow_with_runs([run], (run.started_at, run.id))

        first = await ListOperationRunsUseCase().execute(
            ListOperationRunsCommand(user_id="u1", limit=1), uow
        )
        _ = await ListOperationRunsUseCase().execute(
            ListOperationRunsCommand(
                user_id="u1", limit=1, encoded_cursor=first.next_cursor
            ),
            uow,
        )

        second_call = repo.list_for_user.await_args_list[1].kwargs
        assert second_call["after_started_at"] == run.started_at
        assert second_call["after_id"] == run.id

    @pytest.mark.asyncio
    async def test_cursor_from_another_sort_key_starts_at_first_page(self):
        """A cursor minted under a different sort cannot bound this page."""
        uow, repo = _uow_with_runs([], None)
        foreign = encode_cursor(
            PageCursor(
                sort_key="title_asc",
                sort_value=datetime(2026, 8, 1, tzinfo=UTC).isoformat(),
                last_id=uuid7(),
            )
        )

        _ = await ListOperationRunsUseCase().execute(
            ListOperationRunsCommand(user_id="u1", encoded_cursor=foreign), uow
        )

        call = repo.list_for_user.await_args.kwargs
        assert call["after_started_at"] is None
        assert call["after_id"] is None


class TestWorkflowRunsInTheList:
    NOON = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)

    async def test_the_two_tables_make_one_page_in_start_order(self):
        """A full page takes the newest of both, and its last row is the cursor."""
        first, third = (
            make_operation_run(started_at=self.NOON - timedelta(hours=h))
            for h in (1, 3)
        )
        second, fourth = (
            _workflow_entry(self.NOON - timedelta(hours=h)) for h in (2, 4)
        )
        uow, _ = _uow_with_runs([first, third], None, [second, fourth])

        result = await ListOperationRunsUseCase().execute(
            ListOperationRunsCommand(user_id="u1", limit=3), uow
        )

        assert [e.run.id for e in result.entries] == [
            first.id,
            second.run.id,
            third.id,
        ]
        # Neither table has a further page of its own; the fourth run is left.
        assert result.next_cursor is not None
        assert decode_cursor(result.next_cursor).last_id == third.id

    async def test_no_cursor_when_both_tables_are_spent(self):
        uow, _ = _uow_with_runs(
            [make_operation_run(started_at=self.NOON)],
            None,
            [_workflow_entry(self.NOON)],
        )

        result = await ListOperationRunsUseCase().execute(
            ListOperationRunsCommand(user_id="u1", limit=2), uow
        )

        assert len(result.entries) == 2
        assert result.next_cursor is None

    async def test_a_type_filter_reads_only_the_table_that_holds_the_type(self):
        operation = make_operation_run(started_at=self.NOON)
        workflow = _workflow_entry(self.NOON)

        async def listed(*types: str):
            uow, _ = _uow_with_runs([operation], None, [workflow])
            result = await ListOperationRunsUseCase().execute(
                ListOperationRunsCommand(user_id="u1", operation_types=types), uow
            )
            return [e.run.id for e in result.entries]

        assert await listed("album_enrichment") == [operation.id]
        assert await listed("workflow_run") == [workflow.run.id]
