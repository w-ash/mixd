"""Two imports for one user that meet on an artist neither has seen.

Two real sessions, because the shared ``db_session`` is one transaction and
cannot race itself. The second minter starts while the first one's artist is
uncommitted, so its owner probe finds nobody and only the claim can tell it
who won. Marked ``slow``: real commits against a dedicated engine.
"""

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from pytest_asyncio import fixture as async_fixture
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.config import create_matching_config
from src.domain.entities import ConnectorArtistCredit, Track
from src.domain.matching.artist_resolution import ArtistCreditSource
from src.domain.repositories.minting import MintSummary
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistMapping,
    DBConnectorArtist,
    DBTrackArtist,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_artist, make_track
from tests.integration.lock_probe import racing_sessions, wait_until_blocked

pytestmark = pytest.mark.slow

_USER = "mint-race-probe"
_CONFIG = create_matching_config()


@async_fixture
async def concurrent_sessions(
    postgres_url: str,
    empty_database: None,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with racing_sessions(postgres_url, user_id=_USER) as factory:
        yield factory


async def _seed(
    factory: async_sessionmaker[AsyncSession], identifier: str
) -> tuple[Track, Track]:
    """Two unlinked tracks crediting one stored connector artist."""
    async with factory() as session:
        uow = get_unit_of_work(session)
        _ = await uow.get_artist_connector_repository().upsert_records(
            "spotify",
            [make_connector_artist(identifier, name="Caribou")],
        )
        first, second = await uow.get_track_repository().save_tracks([
            make_track(title=f"{title} {identifier}", artist="Caribou", user_id=_USER)
            for title in ("Odessa", "Sun")
        ])
        await session.commit()
        return first, second


async def _mint(session: AsyncSession, track: Track, identifier: str) -> MintSummary:
    credit = ConnectorArtistCredit(
        credited_name="Caribou", connector_artist_identifier=identifier
    )
    return await (
        get_unit_of_work(session)
        .get_artist_minter()
        .mint(
            "spotify",
            [ArtistCreditSource("t", [credit])],
            {"t": track},
            user_id=_USER,
            config=_CONFIG,
        )
    )


async def test_the_losing_import_credits_the_winners_artist(
    concurrent_sessions: async_sessionmaker[AsyncSession],
):
    identifier = f"sp-race-{uuid4()}"
    first_track, second_track = await _seed(concurrent_sessions, identifier)

    async with concurrent_sessions() as winner, concurrent_sessions() as loser:
        _ = await _mint(winner, first_track, identifier)
        loser_pid = await loser.scalar(sa.select(sa.func.pg_backend_pid()))
        async with asyncio.TaskGroup() as tg:
            racing = tg.create_task(_mint(loser, second_track, identifier))
            await wait_until_blocked(winner, loser_pid)
            await winner.commit()
        await loser.commit()

    async with concurrent_sessions() as session:
        artists = (
            await session.scalars(
                sa.select(DBArtist.id).where(DBArtist.user_id == _USER)
            )
        ).all()
        holder = await session.scalar(
            sa
            .select(DBArtistMapping.artist_id)
            .join(
                DBConnectorArtist,
                DBConnectorArtist.id == DBArtistMapping.connector_artist_id,
            )
            .where(DBConnectorArtist.connector_artist_identifier == identifier)
        )
        credited = (
            await session.execute(
                sa.select(DBTrackArtist.track_id, DBTrackArtist.artist_id).where(
                    DBTrackArtist.user_id == _USER
                )
            )
        ).all()

    assert artists == [holder]
    assert dict(credited) == {first_track.id: holder, second_track.id: holder}
    assert racing.result() == MintSummary(created=0, reused=1, linked=1)
