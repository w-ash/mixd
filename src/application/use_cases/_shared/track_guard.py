"""Ownership gate shared by the batch writes that store a caller's track ids."""

from collections.abc import Sequence
from uuid import UUID

from src.domain.exceptions import NotFoundError
from src.domain.repositories.uow import UnitOfWorkProtocol


async def require_owned_tracks(
    uow: UnitOfWorkProtocol, track_ids: Sequence[UUID], *, user_id: str
) -> None:
    """Refuse the whole batch unless every track is the user's own.

    Row-level security does not cover this: the new rows carry the caller's own
    user_id, and foreign keys ignore the policies.

    Raises:
        NotFoundError: If a track does not exist or belongs to another user.
    """
    owned = await uow.get_track_repository().find_owned_ids(track_ids, user_id=user_id)
    if missing := [tid for tid in track_ids if tid not in owned]:
        raise NotFoundError(f"{len(missing)} track(s) not found, first: {missing[0]}")
