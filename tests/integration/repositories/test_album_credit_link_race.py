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

from src.application.services.track_resolution import TrackResolutionService
from src.domain.entities import Album, Artist, ArtistCredit
from src.domain.entities.album_facts import AlbumFacts
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumArtist,
    DBAlbumMapping,
    DBTrack,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_track, make_track
from tests.fixtures.contention import racing_sessions, wait_until_blocked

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


async def _import(session: AsyncSession, title: str, album_id: str, album: str) -> None:
    """One track from a service, up to the commit."""
    _ = await TrackResolutionService().ingest(
        "spotify",
        [
            make_connector_track(
                f"trk-{title}",
                title=title,
                artist="Caribou",
                connector_artist_identifier="ar-caribou",
                album=album,
                album_identifier=album_id,
                album_facts=AlbumFacts(format="album"),
            )
        ],
        get_unit_of_work(session),
        user_id=_USER,
    )


async def _two_albums(
    sessions: async_sessionmaker[AsyncSession],
) -> tuple[UUID, UUID]:
    """Two editions that an import could not join, the older one first."""
    for title, album in (("Sun", "Swim"), ("Kaili", "Swim Again")):
        async with sessions() as session:
            await _import(session, title, f"al-{title}", album)
            await session.commit()
    async with sessions() as session:
        first, second = await session.scalars(
            sa.select(DBAlbum.id).order_by(DBAlbum.created_at)
        )
    return first, second


async def _shelves(session: AsyncSession) -> dict[UUID, set[str]]:
    rows = await session.execute(sa.select(DBTrack.album_id, DBTrack.title))
    shelves: dict[UUID, set[str]] = {}
    for album_id, title in rows:
        shelves.setdefault(album_id, set()).add(title)
    return shelves


async def test_an_import_that_waits_for_a_merge_finds_the_album_that_stays(
    concurrent_sessions: async_sessionmaker[AsyncSession],
):
    """It read the album before the merge, and must not place a track on it."""
    kept, gone = await _two_albums(concurrent_sessions)

    async with concurrent_sessions() as merging, concurrent_sessions() as importing:
        await (
            get_unit_of_work(merging)
            .get_album_placement_repository()
            .merge({gone: kept}, user_id=_USER)
        )
        pid = await importing.scalar(sa.select(sa.func.pg_backend_pid()))
        async with asyncio.TaskGroup() as tg:
            _ = tg.create_task(_import(importing, "Bowls", "al-Kaili", "Swim Again"))
            await wait_until_blocked(merging, pid)
            await merging.commit()
        await importing.commit()

    async with concurrent_sessions() as session:
        assert await _shelves(session) == {kept: {"Sun", "Kaili", "Bowls"}}


async def _place_by_name(session: AsyncSession, title: str) -> None:
    """One track that only names its album. It writes no album and no mapping."""
    _ = await TrackResolutionService().ingest(
        "lastfm",
        [
            make_connector_track(
                f"trk-{title}",
                "lastfm",
                title=title,
                artist="Caribou",
                album="Swim Again",
            )
        ],
        get_unit_of_work(session),
        user_id=_USER,
    )


@pytest.mark.parametrize("by_name", [False, True])
async def test_a_merge_that_waits_for_an_import_takes_its_track_along(
    concurrent_sessions: async_sessionmaker[AsyncSession], by_name: bool
):
    kept, gone = await _two_albums(concurrent_sessions)

    async with concurrent_sessions() as importing, concurrent_sessions() as merging:
        if by_name:
            await _place_by_name(importing, "Bowls")
        else:
            await _import(importing, "Bowls", "al-Kaili", "Swim Again")
        pid = await merging.scalar(sa.select(sa.func.pg_backend_pid()))
        async with asyncio.TaskGroup() as tg:
            _ = tg.create_task(
                get_unit_of_work(merging)
                .get_album_placement_repository()
                .merge({gone: kept}, user_id=_USER)
            )
            await wait_until_blocked(importing, pid)
            await importing.commit()
        await merging.commit()

    async with concurrent_sessions() as session:
        assert await _shelves(session) == {kept: {"Sun", "Kaili", "Bowls"}}
        mapped = await session.scalars(sa.select(DBAlbumMapping.album_id))
        assert set(mapped) == {kept}
