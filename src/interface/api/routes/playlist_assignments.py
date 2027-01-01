"""Playlist rules: list, create and remove them.

The sync target ``<service>:playlist_rules`` applies the rules.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from src.application.runner import execute_use_case
from src.application.use_cases._shared.sync_targets import sync_target_name
from src.application.use_cases.create_playlist_assignments import (
    run_create_playlist_assignments,
)
from src.application.use_cases.delete_playlist_assignment import (
    DeletePlaylistAssignmentCommand,
    DeletePlaylistAssignmentUseCase,
)
from src.application.use_cases.list_playlist_assignments import (
    ListPlaylistAssignmentsCommand,
    ListPlaylistAssignmentsUseCase,
)
from src.application.use_cases.preview_playlist_assignments import (
    run_preview_playlist_assignments,
)
from src.application.use_cases.restore_playlist_assignment import (
    RestorePlaylistAssignmentCommand,
    RestorePlaylistAssignmentUseCase,
)
from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.playlist_assignments import (
    AssignmentListResponse,
    AssignmentPreviewRequest,
    AssignmentPreviewResponse,
    AssignmentSchema,
    CreateAssignmentsRequest,
    CreateAssignmentsResponse,
)
from src.interface.api.services.sync_runs import launch_sync_of_saved

router = APIRouter(prefix="/playlist-assignments", tags=["playlist-assignments"])


@router.get("")
async def list_assignments(
    user_id: str = Depends(get_current_user_id),
) -> AssignmentListResponse:
    """List the user's rules, by service and playlist name."""
    command = ListPlaylistAssignmentsCommand(user_id=user_id)
    result = await execute_use_case(
        lambda uow: ListPlaylistAssignmentsUseCase().execute(command, uow),
        user_id=user_id,
    )
    return AssignmentListResponse(
        data=[AssignmentSchema.model_validate(rule) for rule in result.assignments]
    )


@router.post("", status_code=202)
async def create_assignments(
    body: CreateAssignmentsRequest,
    user_id: str = Depends(get_current_user_id),
) -> CreateAssignmentsResponse:
    """Make the rule for each playlist, and start the sync that applies it."""
    try:
        result = await run_create_playlist_assignments(
            user_id,
            body.connector_playlist_ids,
            body.action_type,
            body.action_value,
            replaced_ratings=body.replaced_ratings,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    target = sync_target_name(result.service, "playlist_rules")
    launched = await launch_sync_of_saved(user_id, target)
    return CreateAssignmentsResponse(
        assignments=[AssignmentSchema.model_validate(r) for r in result.assignments],
        sync=launched if isinstance(launched, str) else "started",
        operation=None if isinstance(launched, str) else launched,
        changed_count=result.changed_count,
    )


@router.post("/preview")
async def preview_assignments(
    body: AssignmentPreviewRequest,
    user_id: str = Depends(get_current_user_id),
) -> AssignmentPreviewResponse:
    """Tell which rating rules a new one would replace. Changes nothing."""
    try:
        result = await run_preview_playlist_assignments(
            user_id, body.connector_playlist_ids, body.action_value
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return AssignmentPreviewResponse.model_validate(result)


@router.post("/{assignment_id}/restore")
async def restore_assignment(
    assignment_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> AssignmentSchema:
    """Bring a removed rule back as it was, with the songs that it handled.

    409 if the playlist has another rating rule since.
    """
    command = RestorePlaylistAssignmentCommand(user_id, assignment_id)
    result = await execute_use_case(
        lambda uow: RestorePlaylistAssignmentUseCase().execute(command, uow),
        user_id=user_id,
    )
    return AssignmentSchema.model_validate(result.assignment)


@router.delete("/{assignment_id}", status_code=204)
async def delete_assignment(
    assignment_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> None:
    """Remove a rule. The ratings and tags that it gave stay."""
    cmd = DeletePlaylistAssignmentCommand(user_id=user_id, assignment_id=assignment_id)
    result = await execute_use_case(
        lambda uow: DeletePlaylistAssignmentUseCase().execute(cmd, uow),
        user_id=user_id,
    )
    if not result.deleted:
        raise HTTPException(status_code=404, detail="Rule not found")
