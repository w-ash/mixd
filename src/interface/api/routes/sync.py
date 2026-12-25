"""The sync targets, and the one route that starts any of them."""

from collections.abc import Mapping

from fastapi import APIRouter, Depends

from src.domain.entities.connector import Connection
from src.interface.api.deps import get_current_user_id, sync_target_access
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.schemas.sync import (
    SyncRunRequest,
    SyncTargetId,
    SyncTargetListResponse,
)
from src.interface.api.services.sync_runs import launch_sync

router = APIRouter(prefix="/sync/targets", tags=["sync"])


@router.get("")
async def list_sync_targets(
    access: Mapping[str, Connection] = Depends(sync_target_access),
) -> SyncTargetListResponse:
    """The sync targets this server can dispatch, and whether this user can run them.

    No use case: the credential probe is the OAuth carve-out the dependency
    already owns.
    """
    return SyncTargetListResponse.from_registry(access)


@router.post("/{target}/run")
async def run_sync_target(
    target: SyncTargetId,
    body: SyncRunRequest,
    user_id: str = Depends(get_current_user_id),
) -> OperationStartedResponse:
    """Start one sync in the background and return the handle of its progress."""
    return await launch_sync(user_id, target, body.to_options())
