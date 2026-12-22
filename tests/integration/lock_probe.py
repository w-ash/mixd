"""Two sessions that really race, and PostgreSQL's word on who waits."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.infrastructure.persistence.database.db_connection import create_session_factory
from src.infrastructure.persistence.database.user_context import user_context


@asynccontextmanager
async def racing_sessions(
    postgres_url: str, *, user_id: str
) -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    """A factory whose sessions really do run in separate transactions.

    They have the app's role and act as ``user_id``. They commit, so nothing
    rolls their rows back: take the ``empty_database`` fixture too.
    """
    engine = create_async_engine(postgres_url)
    try:
        with user_context(user_id):
            yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def wait_until_blocked(session: AsyncSession, pid: int) -> None:
    """Return once PostgreSQL reports that ``pid`` waits on another backend."""
    for _ in range(1000):
        if await session.scalar(
            sa.select(sa.func.cardinality(sa.func.pg_blocking_pids(pid)))
        ):
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"backend {pid} never waited on another one")
