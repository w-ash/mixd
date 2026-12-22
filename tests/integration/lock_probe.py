"""Make a two-session race deterministic by asking PostgreSQL who waits."""

import asyncio

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession


async def wait_until_blocked(session: AsyncSession, pid: int) -> None:
    """Return once PostgreSQL reports that ``pid`` waits on another backend."""
    for _ in range(1000):
        if await session.scalar(
            sa.select(sa.func.cardinality(sa.func.pg_blocking_pids(pid)))
        ):
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"backend {pid} never waited on another one")
