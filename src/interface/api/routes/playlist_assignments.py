"""Playlist assignment endpoints.

Single-assignment ops (create, apply-one, delete) run synchronously and
return their result inline. Bulk apply runs in the background via SSE
because applying every assignment for a user can walk thousands of
tracks across multiple Spotify playlists; clients poll progress via the
shared ``GET /operations/{operation_id}/progress`` SSE endpoint.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from src.application.runner import execute_use_case
from src.application.use_cases.apply_playlist_assignments import (
    apply_to_operation_result,
    run_apply_playlist_assignments,
)
from src.application.use_cases.create_and_apply_assignment import (
    CreateAndApplyAssignmentCommand,
    CreateAndApplyAssignmentUseCase,
)
from src.application.use_cases.delete_playlist_assignment import (
    DeletePlaylistAssignmentCommand,
    DeletePlaylistAssignmentUseCase,
)
from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.schemas.playlist_assignments import (
    ApplyResultSchema,
    AssignmentSchema,
    CreateAssignmentRequest,
    CreateAssignmentResponse,
)
from src.interface.api.services.progress import OperationBoundEmitter
from src.interface.api.services.sse_operations import launch_sse_operation

router = APIRouter(prefix="/playlist-assignments", tags=["playlist-assignments"])


@router.post("", status_code=201)
async def create_and_apply_assignment(
    body: CreateAssignmentRequest,
    user_id: str = Depends(get_current_user_id),
) -> CreateAssignmentResponse:
    """Create an assignment and apply it to the playlist's tracks.

    Create and apply share one session to halve connection churn. The create
    leg commits first; if the apply leg errors, the assignment persists and
    can be retried via ``POST /{id}/apply``.
    """
    command = CreateAndApplyAssignmentCommand(
        user_id=user_id,
        connector_playlist_id=body.connector_playlist_id,
        action_type=body.action_type,
        raw_action_value=body.action_value,
    )
    result = await execute_use_case(
        lambda uow: CreateAndApplyAssignmentUseCase().execute(command, uow),
        user_id=user_id,
    )
    return CreateAssignmentResponse(
        assignment=AssignmentSchema.model_validate(result.assignment),
        result=ApplyResultSchema.model_validate(result.apply_result),
    )


@router.post("/{assignment_id}/apply")
async def apply_assignment(
    assignment_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> ApplyResultSchema:
    """Re-run the engine for a single existing assignment."""
    apply_result = await run_apply_playlist_assignments(
        user_id=user_id,
        assignment_ids=[assignment_id],
    )
    apply_result.raise_if_skipped()
    return ApplyResultSchema.model_validate(apply_result)


@router.post("/apply-bulk", status_code=202)
async def apply_bulk_assignments(
    user_id: str = Depends(get_current_user_id),
) -> OperationStartedResponse:
    """Apply every active assignment for the user in the background.

    Returns immediately with an ``operation_id``. Progress streams via the
    shared ``GET /operations/{operation_id}/progress`` SSE endpoint. The
    seam-level recorder writes one ``OperationRun`` row of type
    ``apply_assignments_bulk`` so the result is auditable from the
    Import History page after the run completes.
    """

    async def _apply(emitter: OperationBoundEmitter) -> object:
        return apply_to_operation_result(
            await run_apply_playlist_assignments(
                user_id=user_id, progress_emitter=emitter
            )
        )

    return await launch_sse_operation(
        user_id=user_id,
        operation_type="apply_assignments_bulk",
        coro_factory=_apply,
        name_prefix="apply_bulk",
    )


@router.delete("/{assignment_id}", status_code=204)
async def delete_assignment(
    assignment_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> None:
    """Remove an assignment. Already-applied tags/preferences are preserved."""
    cmd = DeletePlaylistAssignmentCommand(user_id=user_id, assignment_id=assignment_id)
    result = await execute_use_case(
        lambda uow: DeletePlaylistAssignmentUseCase().execute(cmd, uow),
        user_id=user_id,
    )
    if not result.deleted:
        raise HTTPException(status_code=404, detail="Assignment not found")
