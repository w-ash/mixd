"""Playlist writes that every service sends in one way: once.

A create or an add that gets no answer can have worked. Sent again, it makes a second
playlist, or adds the songs twice. The client sends these calls with ``repeat=False``.
"""

from collections.abc import Awaitable, Callable, Sequence
from itertools import batched
from typing import Final

import httpx2

from src.config import get_logger
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ConnectorSyncError,
    PlaylistMayExistError,
)
from src.domain.playlist.edits import Sent, SentReport, SongsAdded
from src.infrastructure.connectors._shared.connections import service_label

logger = get_logger(__name__).bind(service="playlist_writes")

# The service said yes, in an answer that can't be read.
UNREADABLE_ANSWER: Final = (ValueError, ConnectorSyncError)


def may_have_arrived(error: Exception) -> bool:
    """True when the service can have done what a request asked, although it failed."""
    if isinstance(error, httpx2.HTTPStatusError):
        return error.response.is_server_error
    return not isinstance(error, httpx2.ConnectError | httpx2.ConnectTimeout)


def why_it_failed(error: Exception) -> str:
    """The reason, for a person to read."""
    if isinstance(error, httpx2.HTTPStatusError):
        return f"it answered with an error ({error.response.status_code})"
    if isinstance(error, UNREADABLE_ANSWER):
        return "it gave an answer that mixd can't read"
    return "it gave no answer"


async def create_once[T](service: str, create: Awaitable[T]) -> T:
    """Create a playlist and give what the service answers.

    Raises:
        PlaylistMayExistError: If the service gave no answer, or one that can't be
            read.
        ConnectorSyncError: If it refused.
    """
    try:
        return await create
    except httpx2.HTTPError as error:
        if may_have_arrived(error):
            raise PlaylistMayExistError(service_label(service)) from error
        raise ConnectorSyncError(service, why_it_failed(error)) from error
    except UNREADABLE_ANSWER as error:
        raise PlaylistMayExistError(service_label(service)) from error


async def add_in_batches(
    song_ids: Sequence[str],
    batch_size: int,
    add: Callable[[list[str]], Awaitable[object]],
    report: SentReport,
) -> SongsAdded:
    """Add songs at the end, in order. The first batch that fails is the last one."""
    added = 0
    for batch in batched(song_ids, batch_size, strict=False):
        report(Sent(added, len(batch)))
        try:
            _ = await add(list(batch))
        except ConnectorActionRequiredError:
            report(Sent(added))
            raise
        except (httpx2.HTTPError, *UNREADABLE_ANSWER) as error:
            logger.warning(
                "A batch of songs failed", added=added, batch=len(batch), exc_info=True
            )
            in_doubt = len(batch) if may_have_arrived(error) else 0
            report(Sent(added, in_doubt))
            return SongsAdded(added, in_doubt, why_it_failed(error))
        added += len(batch)
        report(Sent(added))
    return SongsAdded(added)
