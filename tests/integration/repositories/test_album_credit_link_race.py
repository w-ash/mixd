"""Two transactions that write the same albums.

Two real sessions, because the shared ``db_session`` is one transaction and
cannot race itself. ``link_credit_artists`` reads the credit as unlinked, then
waits on a row that the other transaction has just linked. Every batch locks
its albums in one order. Marked ``slow``: real commits against a dedicated
engine.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from functools import partial
from types import SimpleNamespace
from uuid import UUID

import pytest
from pytest_asyncio import fixture as async_fixture
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases import enrich_albums
from src.domain.entities import Album, Artist, ArtistCredit, ConnectorArtistCredit
from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.album_facts import AlbumFacts
from src.domain.matching.album_enrichment import AlbumPayload
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumArtist,
    DBAlbumMapping,
    DBTrack,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from src.infrastructure.persistence.unit_of_work import DatabaseUnitOfWork
from tests.fixtures import make_connector_track, make_track
from tests.fixtures.contention import racing_sessions, wait_until_blocked
from tests.fixtures.mocks import make_mock_album_enrichment_provider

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


async def test_two_lookups_that_each_read_one_half_join_them(
    concurrent_sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
):
    """Neither knows the other's barcode when it asks, and one of them has to see both."""
    shelved: list[UUID] = []
    for service, track in (("spotify", "Sun"), ("apple", "Kaili")):
        async with concurrent_sessions() as session:
            _ = await TrackResolutionService().ingest(
                service,
                [
                    make_connector_track(
                        f"trk-{track}",
                        service,
                        title=track,
                        artist="Caribou",
                        album="Swim",
                        album_identifier=f"al-{service}",
                    )
                ],
                get_unit_of_work(session),
                user_id=_USER,
            )
            await session.commit()
            newest = sa.select(DBAlbum.id).order_by(DBAlbum.created_at.desc()).limit(1)
            shelved.append((await session.scalars(newest)).one())
    assert len(set(shelved)) == 2
    both_asked = asyncio.Barrier(2)

    async def _answers(
        service: str, identifiers: Sequence[str]
    ) -> BatchAnswers[str, AlbumPayload]:
        _ = await both_asked.wait()
        return BatchAnswers({
            identifier: AlbumPayload(
                ConnectorAlbum(
                    service,
                    identifier,
                    "Swim",
                    artists=(ConnectorArtistCredit("Caribou"),),
                    barcode="880319463921",
                    format="album",
                ),
                (),
            )
            for identifier in identifiers
        })

    monkeypatch.setattr(
        enrich_albums,
        "resolve_album_payload_connector",
        lambda service, _uow: SimpleNamespace(
            get_album_payloads=partial(_answers, service)
        ),
    )
    monkeypatch.setattr(
        DatabaseUnitOfWork,
        "get_album_enrichment_provider",
        lambda _: make_mock_album_enrichment_provider(),
    )

    async def _look(album_id: UUID) -> None:
        async with concurrent_sessions() as session:
            _ = await enrich_albums.EnrichAlbumsUseCase().execute(
                enrich_albums.EnrichAlbumsCommand(_USER, (album_id,)),
                get_unit_of_work(session),
            )

    async with asyncio.timeout(20), asyncio.TaskGroup() as tg:
        for album_id in shelved:
            _ = tg.create_task(_look(album_id))

    async with concurrent_sessions() as session:
        assert await _shelves(session) == {shelved[0]: {"Sun", "Kaili"}}
