"""Force the order of two writers in separate transactions."""

import asyncio

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession


async def wait_until_blocked_by(
    blocker_pid: int, writer: asyncio.Task[None], observer: AsyncSession
) -> None:
    """Return when another session waits for a lock that ``blocker_pid`` holds."""
    waiting = sa.text(
        "SELECT count(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))"
    )
    async with asyncio.timeout(10):
        while not await observer.scalar(waiting, {"pid": blocker_pid}):
            assert not writer.done(), "the second writer never waited"
            await asyncio.sleep(0.01)
