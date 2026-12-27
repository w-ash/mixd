"""The last step of an import: complete what the stored songs still lack."""

from src.application.use_cases._shared.album_placement import (
    place_library_tracks,
    place_library_tracks_by_name,
)
from src.application.use_cases._shared.artist_credits import (
    link_stored_credits,
    read_unidentified_records,
)
from src.application.use_cases._shared.artist_groups import regroup
from src.application.use_cases._shared.batch_commit import commit_batch
from src.config import get_logger
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


async def _regroup_artists(uow: UnitOfWorkProtocol, *, user_id: str) -> None:
    """Group the artists again, for the songs that the import brought or linked.

    The import's own transactions link most new songs, and none of them says so
    here. With nothing to change this takes three reads.
    """
    await regroup(uow, user_id=user_id)
    await commit_batch(uow)


async def complete_after_import(uow: UnitOfWorkProtocol, *, user_id: str) -> None:
    """Link the user's songs to their artists and albums.

    The import has committed its own work. A failure here is logged and does
    not change the import's result: the next import tries again.
    """
    # What a service says about a song can name its album too, so that comes first.
    for step in (
        read_unidentified_records,
        link_stored_credits,
        _regroup_artists,
        place_library_tracks,
        place_library_tracks_by_name,
    ):
        try:
            _ = await step(uow, user_id=user_id)
        except Exception:
            logger.exception("Step after an import failed", step=step.__name__)
            await uow.rollback()
