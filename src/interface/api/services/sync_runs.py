"""Starts a sync that a user asked for, from the Sync page or the chat."""

from typing import Literal

from src.application.runner import execute_use_case
from src.application.services.sync_target_runner import hold_by_hand
from src.application.use_cases._shared.sync_targets import (
    SyncOptions,
    sync_operation_type,
    sync_targets,
)
from src.application.use_cases.list_operation_runs import (
    ListOperationRunsCommand,
    ListOperationRunsUseCase,
)
from src.config import get_logger
from src.domain.exceptions import NotFoundError, SyncAlreadyRunningError
from src.interface.api.deps import require_sync_target_access
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.services.progress import OperationBoundEmitter
from src.interface.api.services.sse_operations import launch_sse_operation

logger = get_logger(__name__)


async def launch_sync(
    user_id: str, target: str, options: SyncOptions, *, initiated_by: str = "manual"
) -> OperationStartedResponse:
    """Check that the sync can run, then start it in the background.

    Raises:
        NotFoundError: If no connector has the target.
        ValueError: If the target doesn't take one of the options.
        ConnectorAuthRequiredError: If the user's sign-in can't do it.
        SyncAlreadyRunningError: If it runs already.
    """
    spec = sync_targets().get(target)
    if spec is None:
        raise NotFoundError(f"No sync target {target!r}")
    spec.check(options)
    await require_sync_target_access(spec, user_id)

    hold = await hold_by_hand(spec, user_id)

    async def _sync(emitter: OperationBoundEmitter) -> object:
        async with hold:
            hold.result = await spec.run(user_id, options, emitter)
            return hold.result

    try:
        return await launch_sse_operation(
            user_id=user_id,
            operation_type=sync_operation_type(target),
            coro_factory=_sync,
            name_prefix="sync",
            initiated_by=initiated_by,
        )
    except BaseException:
        # It never started, so nothing else gives the hold back.
        async with hold:
            raise


async def launch_sync_of_saved(
    user_id: str, target: str
) -> OperationStartedResponse | Literal["running", "not_started"]:
    """Start the sync that acts on what the request has saved.

    Gives why it did not if the target runs already or can't start: what is saved
    stays, and the next run acts on it. So this never fails the request.
    """
    running = ListOperationRunsCommand(
        user_id=user_id,
        limit=1,
        operation_types=[sync_operation_type(target)],
        status="running",
    )
    try:
        runs = await execute_use_case(
            lambda uow: ListOperationRunsUseCase().execute(running, uow),
            user_id=user_id,
        )
        if runs.entries:
            return "running"
        return await launch_sync(user_id, target, SyncOptions())
    except SyncAlreadyRunningError:
        return "running"
    except Exception:
        logger.warning("Sync not started after a save", target=target, exc_info=True)
        return "not_started"
