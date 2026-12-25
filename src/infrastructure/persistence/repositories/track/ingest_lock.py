"""Per-user serialization of the two canonical-track writers.

Two paths create rows in ``tracks`` and both key on the same user-scoped
unique index (``uq_tracks_user_isrc``): the
fire-and-forget play-import resolver, through
``TrackRepository.save_tracks``, and the workflow's ingest through
``TrackResolutionService`` (which takes the lock via
``TrackRepository.acquire_ingest_lock`` before it probes). Left to race,
one blocks on the other's uncommitted index entries until ``lock_timeout``
and the workflow node fails with 55P03.

Both take this advisory lock before any row lock, so there is no cycle for
a deadlock to form on: the loser queues at the lock instead of inside the
index, and enters once the winner's transaction ends.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from src.config.constants import TrackConstants
from src.infrastructure.persistence.repositories._shared.advisory_lock import (
    advisory_lock_keys,
    take_advisory_lock,
)


def ingest_lock_keys(user_id: str) -> tuple[int, int]:
    """The advisory-lock key pair for one user's track ingest."""
    return advisory_lock_keys(TrackConstants.INGEST_LOCK_CLASS, user_id)


async def acquire_user_track_ingest_lock(session: AsyncSession, user_id: str) -> None:
    """Block until this session owns the user's canonical-track ingest lock.

    Transaction-scoped: commit, rollback and connection loss all release it,
    so a failed writer never strands the next one. Callers are free to take
    it inside a larger open transaction — the lock is simply held to that
    transaction's end, which is what makes the whole write, not just one
    statement, exclusive.

    A caller that waits longer than the connection's ``lock_timeout`` fails
    with 55P03, the same classification the seam already handles.
    """
    await take_advisory_lock(session, ingest_lock_keys(user_id))
