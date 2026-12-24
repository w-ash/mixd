"""List the user's long-running processes, newest first."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from attrs import define

from src.application.pagination import (
    cursor_datetime_bound,
    decode_cursor,
    next_page_cursor,
)
from src.config import get_logger
from src.domain.entities.activity import WORKFLOW_RUN_OPERATION_TYPE, ActivityEntry
from src.domain.entities.operation_run import OperationStatus
from src.domain.repositories.operation_run import OPERATION_RUN_SORT
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class ListOperationRunsCommand:
    user_id: str
    limit: int = 20
    encoded_cursor: str | None = None
    operation_types: Sequence[str] | None = None
    status: OperationStatus | None = None
    operation_id: str | None = None


@define(frozen=True, slots=True)
class ListOperationRunsResult:
    entries: list[ActivityEntry]
    next_cursor: str | None


@define(slots=True)
class ListOperationRunsUseCase:
    """Merge the operation runs and the workflow runs into one keyset page.

    Both tables page on ``(start, id)`` descending under the same cursor, so the
    newest ``limit`` of the two pages are the newest ``limit`` overall.
    """

    async def execute(
        self,
        command: ListOperationRunsCommand,
        uow: UnitOfWorkProtocol,
    ) -> ListOperationRunsResult:
        after_started_at: datetime | None = None
        after_id: UUID | None = None
        if command.encoded_cursor is not None:
            decoded = decode_cursor(command.encoded_cursor)
            # A cursor minted under another sort key cannot bound this page;
            # treat it as no cursor (first page) rather than seek from the
            # wrong end. Cursor stores started_at as ISO string; the shared
            # converter parses it back so the repo never sees the wire format.
            if decoded.sort_key == OPERATION_RUN_SORT.key:
                after_started_at = cursor_datetime_bound(
                    OPERATION_RUN_SORT, decoded.sort_value
                )
                after_id = decoded.last_id
            else:
                logger.debug(
                    "Cursor sort key mismatch: "
                    f"cursor={decoded.sort_key}, current={OPERATION_RUN_SORT.key}"
                )

        types = command.operation_types
        entries: list[ActivityEntry] = []
        has_more = False
        async with uow:
            if types is None or any(t != WORKFLOW_RUN_OPERATION_TYPE for t in types):
                runs, runs_key = await uow.get_operation_run_repository().list_for_user(
                    user_id=command.user_id,
                    limit=command.limit,
                    after_started_at=after_started_at,
                    after_id=after_id,
                    operation_types=types,
                    status=command.status,
                    operation_id=command.operation_id,
                )
                entries += [ActivityEntry(run) for run in runs]
                has_more |= runs_key is not None
            if types is None or WORKFLOW_RUN_OPERATION_TYPE in types:
                (
                    workflow_entries,
                    workflows_key,
                ) = await uow.get_workflow_run_repository().list_activity_for_user(
                    user_id=command.user_id,
                    limit=command.limit,
                    after_started_at=after_started_at,
                    after_id=after_id,
                    status=command.status,
                    operation_id=command.operation_id,
                )
                entries += workflow_entries
                has_more |= workflows_key is not None

        entries.sort(key=lambda e: (e.run.started_at, e.run.id), reverse=True)
        page = entries[: command.limit]
        has_more |= len(entries) > len(page)
        return ListOperationRunsResult(
            entries=page,
            next_cursor=next_page_cursor(
                OPERATION_RUN_SORT,
                (page[-1].run.started_at, page[-1].run.id)
                if has_more and page
                else None,
            ),
        )
