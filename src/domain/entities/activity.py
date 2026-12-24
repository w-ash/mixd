"""Activity: every long-running process, whichever table recorded it."""

from collections.abc import Mapping
from typing import Final
from uuid import UUID

from attrs import define

from .operation_run import OperationRun, OperationStatus
from .workflow import RunStatus

# The operation type of a workflow run, which has no ``operation_runs`` row.
WORKFLOW_RUN_OPERATION_TYPE: Final = "workflow_run"

# A workflow run has two words for "not finished" and two for "failed".
WORKFLOW_RUN_STATUS: Final[Mapping[RunStatus, OperationStatus]] = {
    "pending": "running",
    "running": "running",
    "completed": "complete",
    "failed": "error",
    "crashed": "error",
    "cancelled": "cancelled",
}


@define(frozen=True, slots=True)
class WorkflowRunRef:
    """The workflow whose run an activity entry shows."""

    workflow_id: UUID
    name: str
    run_number: int


@define(frozen=True, slots=True)
class ActivityEntry:
    """One long-running process. ``workflow`` is set only for a workflow run."""

    run: OperationRun
    workflow: WorkflowRunRef | None = None
