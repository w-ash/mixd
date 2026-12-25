"""The last step of an import: complete what the stored songs still lack."""

from src.application.use_cases._shared.album_placement import (
    place_library_tracks,
    place_library_tracks_by_name,
)
from src.application.use_cases._shared.artist_credits import identify_credits
from src.config import get_logger
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


async def complete_after_import(uow: UnitOfWorkProtocol, *, user_id: str) -> None:
    """Link the user's songs to their artists and albums.

    The import has committed its own work. A failure here is logged and does
    not change the import's result: the next import tries again.
    """
    # The artists come first: their payloads can name an album too.
    for step in (identify_credits, place_library_tracks, place_library_tracks_by_name):
        try:
            _ = await step(uow, user_id=user_id)
        except Exception:
            logger.exception("Step after an import failed", step=step.__name__)
            await uow.rollback()
