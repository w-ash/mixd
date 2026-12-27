"""What every service's read of a playlist has in common."""

from collections.abc import Awaitable, Callable

from src.config import get_logger

logger = get_logger(__name__).bind(service="playlist_reads")


async def report_page(
    on_page: Callable[[int, int], Awaitable[None]] | None, fetched: int, total: int
) -> None:
    """Tell the caller how far a read is. A callback that fails doesn't end it."""
    if on_page is None:
        return
    try:
        await on_page(fetched, total)
    except Exception:
        logger.debug("Progress callback raised; continuing fetch", exc_info=True)
