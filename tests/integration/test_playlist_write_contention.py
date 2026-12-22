"""Playlist edits that overlap must each keep what the other one saved.

Each test uses two real sessions on its own engine, because the shared
``db_session`` fixture is one transaction. The order is explicit: the first
writer saves without a commit, the test waits until PostgreSQL reports that the
second writer is blocked by it, and only then does the first writer commit.

Marked ``slow``: real commits against a dedicated engine, plus its own cleanup.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from pytest_asyncio import fixture as async_fixture
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.application.use_cases.add_playlist_tracks import (
    AddPlaylistTracksCommand,
    AddPlaylistTracksUseCase,
)
from src.application.use_cases.remove_playlist_entries import (
    RemovePlaylistEntriesCommand,
    RemovePlaylistEntriesUseCase,
)
from src.application.use_cases.reorder_playlist_entries import (
    ReorderPlaylistEntriesCommand,
    ReorderPlaylistEntriesUseCase,
)
from src.application.use_cases.repair_unresolved_entries import (
    RepairUnresolvedEntriesCommand,
    RepairUnresolvedEntriesUseCase,
)
from src.application.use_cases.update_canonical_playlist import (
    UpdateCanonicalPlaylistCommand,
    UpdateCanonicalPlaylistUseCase,
)
from src.domain.entities.playlist import ConnectorTrackRef, Playlist, PlaylistEntry
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import NotFoundError
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.database.db_connection import create_session_factory
from src.infrastructure.persistence.database.models import (
    DBConnectorTrack,
    DBPlaylist,
    DBTrack,
    DBTrackMapping,
)
from src.infrastructure.persistence.database.user_context import user_context
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from src.infrastructure.persistence.repositories.playlist.core import PlaylistRepository
from src.infrastructure.persistence.repositories.track.connector import (
    TrackConnectorRepository,
)
from src.infrastructure.persistence.repositories.track.core import TrackRepository
from tests.fixtures import make_mock_metric_config, make_track
from tests.fixtures.contention import wait_until_blocked_by

pytestmark = pytest.mark.slow

_USER = "playlist-contention-probe"
_SERVICE_ID = "repair-contention-probe"

type Sessions = async_sessionmaker[AsyncSession]
type Edit = Callable[[UnitOfWorkProtocol, Playlist], Awaitable[object]]


@async_fixture
async def concurrent_sessions(
    postgres_url: str, _test_engine: AsyncEngine
) -> AsyncIterator[Sessions]:
    """A factory whose sessions really do run in separate transactions."""
    # A wait that does not end fails the test, and does not hold the run.
    engine = create_async_engine(
        postgres_url,
        connect_args={"options": "-c lock_timeout=10s -c statement_timeout=20s"},
    )
    try:
        with user_context(_USER):
            yield create_session_factory(engine)
    finally:
        async with _test_engine.begin() as conn:
            for model in (DBPlaylist, DBTrackMapping, DBTrack):
                _ = await conn.execute(sa.delete(model).where(model.user_id == _USER))
            _ = await conn.execute(
                sa.delete(DBConnectorTrack).where(
                    DBConnectorTrack.connector_track_identifier == _SERVICE_ID
                )
            )
        await engine.dispose()


async def _seed(factory: Sessions) -> tuple[Playlist, Track]:
    """A committed playlist of A, B and C, and a track D outside it."""
    async with factory() as session:
        tracks = [
            await TrackRepository(session).save_track(
                make_track(title=title, artist=f"{title} Artist", user_id=_USER)
            )
            for title in "ABCD"
        ]
        playlist = await PlaylistRepository(session).save_playlist(
            Playlist(
                name="Old name",
                user_id=_USER,
                entries=[PlaylistEntry(track=track) for track in tracks[:3]],
            )
        )
        await session.commit()
    return playlist, tracks[3]


async def _load(factory: Sessions, playlist: Playlist) -> tuple[str, str]:
    """The name of the playlist, and the titles in it."""
    async with factory() as session:
        saved = await PlaylistRepository(session).get_playlist_by_id(
            playlist.id, user_id=_USER
        )
    titles = "".join(e.track.title for e in saved.entries if e.track is not None)
    return saved.name, titles


async def _overlap(
    factory: Sessions, playlist: Playlist, *, first: Edit, second: Edit
) -> None:
    """Commit ``first`` while ``second`` waits for it."""

    async def _run_second() -> None:
        async with factory() as session:
            _ = await second(get_unit_of_work(session), playlist)

    async with factory() as session, factory() as observer:
        _ = await first(get_unit_of_work(session), playlist)
        pid = await session.scalar(sa.text("SELECT pg_backend_pid()"))
        writer = asyncio.create_task(_run_second())
        await wait_until_blocked_by(pid, writer, observer)
        await session.commit()
        await writer


async def _drop_a_and_swap(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
    """Save C, B: the state after a removal and a move."""
    _, b, c = playlist.entries
    _ = await uow.get_playlist_repository().save_playlist(playlist.with_entries([c, b]))


async def _rename(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
    _ = await UpdateCanonicalPlaylistUseCase(
        metric_config=make_mock_metric_config()
    ).execute(
        UpdateCanonicalPlaylistCommand(
            user_id=_USER, playlist_id=str(playlist.id), playlist_name="New name"
        ),
        uow,
    )


async def test_a_rename_keeps_a_removal_and_a_move(concurrent_sessions: Sessions):
    playlist, _ = await _seed(concurrent_sessions)

    await _overlap(
        concurrent_sessions, playlist, first=_drop_a_and_swap, second=_rename
    )

    assert await _load(concurrent_sessions, playlist) == ("New name", "CB")


async def test_a_removal_keeps_a_rename(concurrent_sessions: Sessions):
    playlist, _ = await _seed(concurrent_sessions)

    async def _name_only(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
        await uow.get_playlist_repository().update_details(
            playlist.id, user_id=_USER, name="New name"
        )

    async def _remove_a(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
        _ = await RemovePlaylistEntriesUseCase().execute(
            RemovePlaylistEntriesCommand(
                user_id=_USER,
                playlist_id=playlist.id,
                entry_ids=[playlist.entries[0].id],
            ),
            uow,
        )

    await _overlap(concurrent_sessions, playlist, first=_name_only, second=_remove_a)

    assert await _load(concurrent_sessions, playlist) == ("New name", "BC")


async def test_an_added_track_keeps_a_removal_and_a_move(
    concurrent_sessions: Sessions,
):
    playlist, extra = await _seed(concurrent_sessions)

    async def _add_d(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
        _ = await AddPlaylistTracksUseCase().execute(
            AddPlaylistTracksCommand(
                user_id=_USER, playlist_id=playlist.id, track_ids=[extra.id]
            ),
            uow,
        )

    await _overlap(concurrent_sessions, playlist, first=_drop_a_and_swap, second=_add_d)

    assert await _load(concurrent_sessions, playlist) == ("Old name", "CBD")


async def test_a_repair_keeps_a_removal(concurrent_sessions: Sessions):
    playlist, extra = await _seed(concurrent_sessions)
    async with concurrent_sessions() as session:
        _ = await TrackConnectorRepository(session).map_track_to_connector(
            extra, "spotify", _SERVICE_ID, "direct", 100
        )
        unresolved = PlaylistEntry(
            track=None,
            connector_track_ref=ConnectorTrackRef(
                connector_name="spotify",
                connector_track_identifier=_SERVICE_ID,
                title="D",
            ),
        )
        playlist = await PlaylistRepository(session).save_playlist(
            playlist.with_entries([*playlist.entries, unresolved])
        )
        await session.commit()

    async def _drop_a(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
        _ = await uow.get_playlist_repository().save_playlist(
            playlist.with_entries(playlist.entries[1:])
        )

    async def _repair(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
        _ = await RepairUnresolvedEntriesUseCase().execute(
            RepairUnresolvedEntriesCommand(user_id=_USER, playlist_id=playlist.id), uow
        )

    await _overlap(concurrent_sessions, playlist, first=_drop_a, second=_repair)

    assert await _load(concurrent_sessions, playlist) == ("Old name", "BCD")


async def test_an_order_that_names_a_removed_track_is_refused(
    concurrent_sessions: Sessions,
):
    playlist, _ = await _seed(concurrent_sessions)

    async def _reverse(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
        with pytest.raises(NotFoundError):
            _ = await ReorderPlaylistEntriesUseCase().execute(
                ReorderPlaylistEntriesCommand(
                    user_id=_USER,
                    playlist_id=playlist.id,
                    entry_ids=[entry.id for entry in reversed(playlist.entries)],
                ),
                uow,
            )

    await _overlap(
        concurrent_sessions, playlist, first=_drop_a_and_swap, second=_reverse
    )

    assert await _load(concurrent_sessions, playlist) == ("Old name", "CB")


async def test_a_workflow_append_keeps_a_removal_and_a_move(
    concurrent_sessions: Sessions,
):
    playlist, extra = await _seed(concurrent_sessions)

    async def _append_d(uow: UnitOfWorkProtocol, playlist: Playlist) -> None:
        # Workflows and syncs read the playlist first, in the same session.
        _ = await uow.get_playlist_repository().get_playlist_by_id(
            playlist.id, user_id=_USER
        )
        _ = await UpdateCanonicalPlaylistUseCase(
            metric_config=make_mock_metric_config()
        ).execute(
            UpdateCanonicalPlaylistCommand(
                user_id=_USER,
                playlist_id=str(playlist.id),
                new_tracklist=TrackList(tracks=[extra]),
                append_mode=True,
            ),
            uow,
        )

    async with asyncio.timeout(30):
        await _overlap(
            concurrent_sessions, playlist, first=_drop_a_and_swap, second=_append_d
        )

    assert await _load(concurrent_sessions, playlist) == ("Old name", "CBD")
