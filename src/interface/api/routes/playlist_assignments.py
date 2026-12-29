"""Playlist rules: list, create and remove them.

The sync target ``<service>:playlist_rules`` applies the rules.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from src.application.runner import execute_use_case
from src.application.use_cases.delete_playlist_assignment import (
    DeletePlaylistAssignmentCommand,
    DeletePlaylistAssignmentUseCase,
)
from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.playlist_assignments import (
    AssignmentListResponse,
    CreateAssignmentsRequest,
    CreateAssignmentsResponse,
)

router = APIRouter(prefix="/playlist-assignments", tags=["playlist-assignments"])


@router.get("")
async def list_assignments(
    user_id: str = Depends(get_current_user_id),
) -> AssignmentListResponse:
    """List the user's rules, by service and playlist name."""
    raise NotImplementedError(user_id)


@router.post("", status_code=202)
async def create_assignments(
    body: CreateAssignmentsRequest,
    user_id: str = Depends(get_current_user_id),
) -> CreateAssignmentsResponse:
    """Make the rule for each playlist, and start the sync that applies it."""
    raise NotImplementedError(body, user_id)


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
