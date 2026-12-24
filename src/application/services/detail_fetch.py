"""Fetch the details that a page shows and nobody asked for yet.

A page that shows albums or artists hands them over here. The ones that are due
are looked up together, in the background: the page never waits, and it reads
again while :class:`DetailFetch` says that something is on its way.

In-process and advisory. The rows say what is due, so a restart loses nothing
but the lookups in progress, and the next page starts them again.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime
from functools import partial
from math import inf
from time import monotonic
from typing import Final
from uuid import UUID

from src.application.use_cases.enrich_albums import run_enrich_albums
from src.application.use_cases.enrich_artists import run_enrich_artists
from src.config import get_logger
from src.domain.entities.album import Album
from src.domain.entities.artist import Artist
from src.domain.matching.batch_answers import is_due

logger = get_logger(__name__)

# A service that did not answer is left alone this long, page views or not. A
# page that waits for it would else start the next lookup as the last one ends.
RETRY_AFTER_SECONDS: Final = 300.0

# A page can have read its rows just before a lookup saved more. So it is told to
# read once more when the lookup ended within this time.
SETTLING_SECONDS: Final = 5.0

# Only for a lookup that hangs: every request has its own limit, and what each
# step found is saved.
FETCH_TIMEOUT_SECONDS: Final = 600.0


class DetailFetch:
    """The lookups in progress, and those that ended a short time ago."""

    def __init__(self) -> None:
        self._running: set[UUID] = set()
        self._ended: dict[UUID, float] = {}
        # The loop holds only weak references to its tasks.
        self._tasks: set[asyncio.Task[None]] = set()

    def request(
        self,
        due: Sequence[UUID],
        fetch: Callable[[Sequence[UUID]], Awaitable[object]],
    ) -> bool:
        """Fetch what nobody fetches yet; say whether any of ``due`` is on its way."""
        now = monotonic()
        self._ended = {
            entity_id: ended
            for entity_id, ended in self._ended.items()
            if now - ended < RETRY_AFTER_SECONDS
        }
        new = [i for i in due if i not in self._running and i not in self._ended]
        if new:
            self._running.update(new)
            task = asyncio.create_task(self._run(new, fetch), name="detail_fetch")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return any(
            i in self._running or now - self._ended.get(i, -inf) < SETTLING_SECONDS
            for i in due
        )

    async def _run(
        self,
        entity_ids: Sequence[UUID],
        fetch: Callable[[Sequence[UUID]], Awaitable[object]],
    ) -> None:
        """One lookup. A failure is only logged: the page has what it had."""
        try:
            async with asyncio.timeout(FETCH_TIMEOUT_SECONDS):
                _ = await fetch(entity_ids)
        except Exception:
            logger.warning(
                "Details not fetched", entities=len(entity_ids), exc_info=True
            )
        finally:
            self._running.difference_update(entity_ids)
            ended = monotonic()
            self._ended.update(dict.fromkeys(entity_ids, ended))


_fetch = DetailFetch()


def fetch_album_details(albums: Iterable[Album], *, user_id: str) -> bool:
    """Look up the albums that are due; say whether any is on its way."""
    now = datetime.now(UTC)
    due = [
        album.id
        for album in albums
        if is_due(album.enriched_at, album.release_group_mbid, now=now)
    ]
    return _fetch.request(due, partial(run_enrich_albums, user_id=user_id))


def fetch_artist_details(artists: Iterable[Artist], *, user_id: str) -> bool:
    """Look up the artists that are due; say whether any is on its way."""
    now = datetime.now(UTC)
    due = [
        artist.id
        for artist in artists
        if is_due(artist.enriched_at, artist.mbid, now=now)
    ]
    return _fetch.request(due, partial(run_enrich_artists, user_id=user_id))
