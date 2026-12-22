"""Two preference batches that overlap in opposite orders must both complete.

Each test uses two real sessions on its own engine, because the shared
``db_session`` fixture is one transaction. The order is explicit: the first
writer locks the lower track, the test waits until PostgreSQL reports that the
second writer is blocked by it, and only then does the first writer lock the
higher track. If the second writer already holds the higher track, that is a
deadlock.

Marked ``slow``: real commits against a dedicated engine, plus its own cleanup.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid7

import pytest
from pytest_asyncio import fixture as async_fixture
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.application.use_cases.set_track_preferences import (
    PreferenceChange,
    SetTrackPreferencesCommand,
    SetTrackPreferencesUseCase,
)
from src.infrastructure.persistence.database.db_connection import create_session_factory
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from src.infrastructure.persistence.repositories.track.preferences import (
    TrackPreferenceRepository,
)
from tests.fixtures import make_track_preference, seed_db_track

pytestmark = pytest.mark.slow

_USER = "preference-contention-probe"


@async_fixture
async def concurrent_sessions(
    postgres_url: str,
    _init_test_schema: None,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A factory whose sessions really do run in separate transactions."""
    engine = create_async_engine(postgres_url)
    try:
        yield create_session_factory(engine)
    finally:
        # These sessions COMMIT. The delete cascades to preferences and events.
        async with engine.begin() as conn:
            _ = await conn.execute(
                sa.text("DELETE FROM tracks WHERE user_id = :uid"), {"uid": _USER}
            )
        await engine.dispose()


async def _set(session: AsyncSession, state: str, *track_ids: UUID) -> None:
    await TrackPreferenceRepository(session).set_preferences(
        [
            make_track_preference(track_id=tid, state=state, user_id=_USER)
            for tid in track_ids
        ],
        user_id=_USER,
    )


async def _wait_until_blocked_by(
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


async def _overlap(
    factory: async_sessionmaker[AsyncSession],
    second_writer: Callable[[AsyncSession, UUID, UUID], Awaitable[None]],
) -> dict[str, str]:
    """Run both writers in the forced order and give the states they leave."""
    low, high = sorted((uuid7(), uuid7()))
    async with factory() as session:
        for track_id in (low, high):
            await seed_db_track(session, id=track_id, user_id=_USER)
        await _set(session, "hmm", low, high)
        await session.commit()

    async def _second() -> None:
        async with factory() as session:
            await second_writer(session, low, high)
            await session.commit()

    async with factory() as first, factory() as observer:
        await _set(first, "nah", low)
        pid = await first.scalar(sa.text("SELECT pg_backend_pid()"))
        async with asyncio.TaskGroup() as tg:
            writer = tg.create_task(_second())
            await _wait_until_blocked_by(pid, writer, observer)
            await _set(first, "nah", high)
            await first.commit()

    async with factory() as session:
        stored = await TrackPreferenceRepository(session).get_preferences(
            [low, high], user_id=_USER
        )
    names = {low: "low", high: "high"}
    return {names[tid]: pref.state for tid, pref in stored.items()}


async def test_sets_in_opposite_orders_both_complete(
    concurrent_sessions: async_sessionmaker[AsyncSession],
):
    async def _high_then_low(session: AsyncSession, low: UUID, high: UUID) -> None:
        await _set(session, "star", high, low)

    assert await _overlap(concurrent_sessions, _high_then_low) == {
        "low": "star",
        "high": "star",
    }


async def test_a_batch_that_sets_and_clears_completes(
    concurrent_sessions: async_sessionmaker[AsyncSession],
):
    """The set runs before the removal, so sorted sets alone do not cover it."""

    async def _set_high_clear_low(session: AsyncSession, low: UUID, high: UUID) -> None:
        command = SetTrackPreferencesCommand(
            user_id=_USER,
            changes=[
                PreferenceChange(track_id=high, state="star"),
                PreferenceChange(track_id=low, state=None),
            ],
            source="manual",
            preferred_at=datetime.now(UTC),
        )
        await SetTrackPreferencesUseCase().execute(command, get_unit_of_work(session))

    assert await _overlap(concurrent_sessions, _set_high_clear_low) == {"high": "star"}
