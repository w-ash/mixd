"""Starts a sync that a user asked for, from the Sync page or the chat."""

from src.application.use_cases._shared.sync_targets import (
    SyncOptions,
    sync_operation_type,
    sync_targets,
)
from src.domain.exceptions import NotFoundError
from src.interface.api.deps import require_sync_target_access
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.services.progress import OperationBoundEmitter
from src.interface.api.services.sse_operations import launch_sse_operation


async def launch_sync(
    user_id: str, target: str, options: SyncOptions, *, initiated_by: str = "manual"
) -> OperationStartedResponse:
    """Check that the sync can run, then start it in the background.

    Raises:
        NotFoundError: If no connector has the target.
        ValueError: If the target doesn't take one of the options.
        ConnectorAuthRequiredError: If the user's sign-in can't do it.
    """
    spec = sync_targets().get(target)
    if spec is None:
        raise NotFoundError(f"No sync target {target!r}")
    spec.check(options)
    await require_sync_target_access(spec, user_id)

    async def _sync(emitter: OperationBoundEmitter) -> object:
        return await spec.run(user_id, options, emitter)

    return await launch_sse_operation(
        user_id=user_id,
        operation_type=sync_operation_type(target),
        coro_factory=_sync,
        name_prefix="sync",
        initiated_by=initiated_by,
    )
