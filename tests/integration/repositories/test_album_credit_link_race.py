"""Two transactions that write the same albums.

Two real sessions, because the shared ``db_session`` is one transaction and
cannot race itself. ``link_credit_artists`` reads the credit as unlinked, then
waits on a row that the other transaction has just linked. Every batch locks
its albums in one order. Marked ``slow``: real commits against a dedicated
engine.
"""

import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

import pytest
from pytest_asyncio import fixture as async_fixture
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.domain.entities import Album, Artist, ArtistCredit
from src.infrastructure.persistence.database.models import DBAlbum, DBAlbumArtist
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_track
from tests.integration.lock_probe import racing_sessions, wait_until_blocked

pytestmark = pytest.mark.slow

_USER = "album-link-race-probe"


@async_fixture
async def concurrent_sessions(
    postgres_url: str,
    empty_database: None,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with racing_sessions(postgres_url, user_id=_USER) as factory:
        yield factory


async def test_a_link_committed_during_the_wait_is_kept(
    concurrent_sessions: async_sessionmaker[AsyncSession],
):
    chosen = Artist(name="Nirvana", user_id=_USER)
    evidenced = Artist(name="Nirvana", user_id=_USER)
    album = Album(
        title="Nevermind",
        user_id=_USER,
        artists=[ArtistCredit(credited_name="Nirvana")],
    )
    async with concurrent_sessions() as session:
        uow = get_unit_of_work(session)
        _ = await uow.get_artist_repository().save_artists([chosen, evidenced])
        await uow.get_album_repository().save_albums([album])
        (track,) = await uow.get_track_repository().save_tracks([
            make_track(
                title="Lithium",
                user_id=_USER,
                artists=[ArtistCredit(credited_name="Nirvana", artist_id=evidenced.id)],
            )
        ])
        _ = await uow.get_album_repository().set_track_albums(
            {track.id: album.id}, user_id=_USER
        )
        await session.commit()

    credit = DBAlbumArtist.album_id == album.id
    async with concurrent_sessions() as first, concurrent_sessions() as second:
        _ = await first.execute(
            sa.update(DBAlbumArtist).where(credit).values(artist_id=chosen.id)
        )
        second_pid = await second.scalar(sa.select(sa.func.pg_backend_pid()))
        async with asyncio.TaskGroup() as tg:
            linking = tg.create_task(
                get_unit_of_work(second)
                .get_album_repository()
                .link_credit_artists([album.id], user_id=_USER)
            )
            await wait_until_blocked(first, second_pid)
            await first.commit()
        await second.commit()

    async with concurrent_sessions() as session:
        stored = await session.scalar(sa.select(DBAlbumArtist.artist_id).where(credit))

    assert (linking.result(), stored) == (0, chosen.id)


@pytest.mark.parametrize("write", ["lock", "touch", "mark_enriched"])
async def test_a_batch_waits_at_its_lowest_id_and_holds_nothing_above_it(
    concurrent_sessions: async_sessionmaker[AsyncSession], write: str
):
    # Stored and asked for high id first, so neither gives the order away.
    high, low = (
        Album(
            title="Swim",
            user_id=_USER,
            artists=[ArtistCredit(credited_name="Caribou")],
            id=UUID(int=number),
        )
        for number in (2, 1)
    )
    async with concurrent_sessions() as session:
        albums = get_unit_of_work(session).get_album_repository()
        for album in (high, low):
            await albums.save_albums([album])
        await session.commit()

    async with concurrent_sessions() as first, concurrent_sessions() as second:
        _ = await first.execute(
            sa.select(DBAlbum.id).where(DBAlbum.id == low.id).with_for_update()
        )
        second_pid = await second.scalar(sa.select(sa.func.pg_backend_pid()))
        batch = getattr(get_unit_of_work(second).get_album_repository(), write)
        async with asyncio.TaskGroup() as tg:
            _ = tg.create_task(batch([high.id, low.id], user_id=_USER))
            await wait_until_blocked(first, second_pid)
            free = await first.scalar(
                sa
                .select(DBAlbum.id)
                .where(DBAlbum.id == high.id)
                .with_for_update(skip_locked=True)
            )
            await first.commit()
        await second.commit()

    assert free == high.id
