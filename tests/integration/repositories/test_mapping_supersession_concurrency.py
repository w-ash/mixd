"""Two concurrent ``assert_mappings`` on one live key must not lose a write or a claim.

The shared ``db_session`` fixture cannot express this: it is one session inside
one savepoint, so two "concurrent" writers would share a transaction and the
race would never happen. This module builds a dedicated engine and two real
sessions instead — the pattern ``rls_sessions`` uses in
``tests/integration/connectors/lastfm/test_lastfm_checkpoint_rls.py`` (no RLS
role needed here, only genuine transaction isolation).

What is pinned: whichever writer commits second must either supersede the
other's row or be rejected and retried — never overwrite it and never leave two
live rows on the same key. The retry path exists because the branch where a
conflicting row is superseded mid-statement is undocumented PostgreSQL
internals (memo §10.7). On a ``claim="hold"`` table the second writer is
refused instead, and is told who holds the key.

Marked ``slow``: real commits against a dedicated engine, plus its own cleanup.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pytest_asyncio import fixture as async_fixture
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.domain.repositories.mapping import MappingAssertion
from src.infrastructure.persistence.database.db_connection import create_session_factory
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistMapping,
    DBConnectorArtist,
    DBConnectorTrack,
    DBTrack,
    DBTrackMapping,
)
from src.infrastructure.persistence.database.user_context import user_context
from src.infrastructure.persistence.repositories.artist.connector import (
    ArtistMappingRepository,
)
from src.infrastructure.persistence.repositories.track.connector import (
    TrackMappingRepository,
)

pytestmark = pytest.mark.slow

_USER = "concurrency-probe"


@async_fixture
async def concurrent_sessions(
    postgres_url: str,
    empty_database: None,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A factory whose sessions really do run in separate transactions."""
    engine = create_async_engine(postgres_url)
    try:
        with user_context(_USER):
            yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def _seed(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[UUID, UUID, UUID]:
    """Create two candidate tracks and the connector track they contend over."""
    uid = str(uuid4())[:8]
    async with factory() as session:
        first = DBTrack(user_id=_USER, title=f"A {uid}", artists={"names": ["A"]})
        second = DBTrack(user_id=_USER, title=f"B {uid}", artists={"names": ["B"]})
        ct = DBConnectorTrack(
            connector_name="spotify",
            connector_track_identifier=f"sp_conc_{uid}",
            title=f"CT {uid}",
            artists={"names": ["A"]},
            raw_metadata={},
            last_updated=datetime.now(UTC),
        )
        session.add_all([first, second, ct])
        await session.commit()
        return first.id, second.id, ct.id


def _row(track_id: UUID, ct_id: UUID, confidence: int) -> dict[str, object]:
    return {
        "user_id": _USER,
        "track_id": track_id,
        "connector_track_id": ct_id,
        "connector_name": "spotify",
        "match_method": "isrc",
        "confidence": confidence,
    }


async def _assert_and_commit(
    factory: async_sessionmaker[AsyncSession], row: dict[str, object]
) -> None:
    async with factory() as session:
        await TrackMappingRepository(session).assert_mappings([row])
        await session.commit()


async def test_concurrent_assertions_leave_exactly_one_live_row(
    concurrent_sessions: async_sessionmaker[AsyncSession],
):
    track_a, track_b, ct_id = await _seed(concurrent_sessions)

    async with asyncio.TaskGroup() as tg:
        _ = tg.create_task(
            _assert_and_commit(concurrent_sessions, _row(track_a, ct_id, 70))
        )
        _ = tg.create_task(
            _assert_and_commit(concurrent_sessions, _row(track_b, ct_id, 95))
        )

    async with concurrent_sessions() as session:
        rows = (
            (
                await session.execute(
                    sa
                    .select(DBTrackMapping)
                    .where(DBTrackMapping.connector_track_id == ct_id)
                    .execution_options(include_superseded=True)
                )
            )
            .scalars()
            .all()
        )

    live = [row for row in rows if row.superseded_at is None]
    superseded = [row for row in rows if row.superseded_at is not None]

    assert len(live) == 1
    # No lost update: both decisions are on record whichever order won, and the
    # loser is retired against the winner rather than overwritten.
    assert len(superseded) == 1
    assert {row.track_id for row in rows} == {track_a, track_b}
    assert superseded[0].supersession_reason == "rematch"
    assert superseded[0].superseded_by_id == live[0].id


async def _seed_artists(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[UUID, UUID, UUID]:
    """Create two canonical artists and the connector artist they contend over."""
    uid = str(uuid4())[:8]
    async with factory() as session:
        first = DBArtist(user_id=_USER, name=f"A {uid}")
        second = DBArtist(user_id=_USER, name=f"B {uid}")
        connector_artist = DBConnectorArtist(
            connector_name="spotify",
            connector_artist_identifier=f"sp_conc_{uid}",
            name=f"CA {uid}",
            raw_metadata={},
            last_updated=datetime.now(UTC),
        )
        session.add_all([first, second, connector_artist])
        await session.commit()
        return first.id, second.id, connector_artist.id


def _artist_row(artist_id: UUID, connector_artist_id: UUID) -> dict[str, object]:
    return {
        "user_id": _USER,
        "artist_id": artist_id,
        "connector_artist_id": connector_artist_id,
        "connector_name": "spotify",
        "match_method": "direct",
        "confidence": 100,
    }


async def _wait_until_blocked(session: AsyncSession, pid: int) -> None:
    """Return once PostgreSQL reports that ``pid`` waits on another backend."""
    for _ in range(1000):
        if await session.scalar(
            sa.select(sa.func.cardinality(sa.func.pg_blocking_pids(pid)))
        ):
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"backend {pid} never waited on another one")


@pytest.mark.parametrize("first_commits", [True, False])
async def test_a_claim_racing_an_uncommitted_one_waits_for_its_outcome(
    concurrent_sessions: async_sessionmaker[AsyncSession], first_commits: bool
):
    """The second claimant starts while the first one's row is still invisible.

    No read can show it the first claim, so only the write itself can refuse
    it: held when the first commits, and the key's owner when it rolls back.
    """
    artist_a, artist_b, ca_id = await _seed_artists(concurrent_sessions)

    async def _claim(session: AsyncSession, artist_id: UUID) -> MappingAssertion:
        return await ArtistMappingRepository(session).assert_mappings([
            _artist_row(artist_id, ca_id)
        ])

    async with concurrent_sessions() as first, concurrent_sessions() as second:
        _ = await _claim(first, artist_a)
        second_pid = await second.scalar(sa.select(sa.func.pg_backend_pid()))
        async with asyncio.TaskGroup() as tg:
            racing = tg.create_task(_claim(second, artist_b))
            await _wait_until_blocked(first, second_pid)
            await (first.commit() if first_commits else first.rollback())
        outcome = racing.result()
        await second.commit()

    async with concurrent_sessions() as session:
        owners = (
            await session.scalars(
                sa.select(DBArtistMapping.artist_id).where(
                    DBArtistMapping.connector_artist_id == ca_id
                )
            )
        ).all()

    if first_commits:
        assert outcome.held == {ca_id: artist_a}
        assert not outcome.written
        assert owners == [artist_a]
    else:
        assert not outcome.held
        assert [w.owner_id for w in outcome.written] == [artist_b]
        assert owners == [artist_b]
