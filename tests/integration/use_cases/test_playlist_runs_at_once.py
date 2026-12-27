"""Two runs with one playlist of a service: no one works on what is half written."""

import asyncio
from collections.abc import Sequence

import pytest
from sqlalchemy import text

from src.application.runner import execute_use_case
from src.application.services.connector_playlist_sync_service import (
    sync_connector_playlist,
)
from src.application.use_cases.create_connector_playlist import (
    CreateConnectorPlaylistCommand,
    CreateConnectorPlaylistResult,
    CreateConnectorPlaylistUseCase,
)
from src.application.use_cases.list_connector_playlists import (
    run_list_connector_playlists,
)
from src.application.use_cases.sync_playlist_link import (
    SyncPlaylistLinkCommand,
    SyncPlaylistLinkUseCase,
)
from src.application.workflows.context import create_workflow_context
from src.application.workflows.nodes.source import playlist_source
from src.config.constants import PlaylistConstants
from src.domain.entities.playlist import ConnectorPlaylist
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import ConnectorSyncError, PlaylistBusyError
from src.domain.playlist.edits import (
    PlaylistEdit,
    PlaylistEditType,
    PlaylistOpsOutcome,
    Sent,
    SentReport,
    SongsAdded,
    nobody_asked,
)
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.database.db_connection import get_session
from src.infrastructure.persistence.repositories.playlist.connector import (
    ConnectorPlaylistRepository,
)
from tests.fixtures.db_seeds import commit_mapped_track
from tests.fixtures.service_playlists import (
    FakePlaylistService,
    RemotePlaylists,
    fake_playlists_config,
)
from tests.fixtures.tenants import TEST_USER_ID

pytestmark = pytest.mark.usefixtures("empty_database")


class _HalfWay(FakePlaylistService):
    """Lets the other run in while a write is half done."""

    def __init__(self) -> None:
        super().__init__(RemotePlaylists())
        self.half_done = asyncio.Event()
        # What the write waits for. By default it goes on after a while.
        self.go_on: asyncio.Event | None = None

    async def _pause(self) -> None:
        self.half_done.set()
        await (self.go_on.wait() if self.go_on else asyncio.sleep(0.5))

    async def edit_playlist(
        self,
        playlist_id: str,
        edits: Sequence[PlaylistEdit],
        report: SentReport = nobody_asked,
    ) -> PlaylistOpsOutcome:
        gone = [edit for edit in edits if edit.type is PlaylistEditType.REMOVE]
        _ = await super().edit_playlist(playlist_id, gone, report)
        await self._pause()
        return await super().edit_playlist(
            playlist_id,
            edits[len(gone) :],
            lambda sent: report(Sent(len(gone) + sent.done)),
        )

    async def add_songs(
        self,
        playlist_id: str,
        song_ids: Sequence[str],
        report: SentReport = nobody_asked,
    ) -> SongsAdded:
        await self._pause()
        return await super().add_songs(playlist_id, song_ids, report)


@pytest.fixture
def new_fm(monkeypatch: pytest.MonkeyPatch) -> _HalfWay:
    service = _HalfWay()
    can = frozenset({"playlist_import", "playlist_export", "playlist_sync"})
    registry = discover_connectors() | {"newfm": fake_playlists_config(service, can)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    return service


async def _songs(song_ids: str) -> list[Track]:
    for number, song_id in enumerate(song_ids):
        await commit_mapped_track(
            TEST_USER_ID, "newfm", song_id, duration_ms=200_000 + number * 1000
        )

    async def find(uow: UnitOfWorkProtocol) -> list[Track]:
        async with uow:
            found = await uow.get_connector_repository().find_tracks_by_connectors(
                [("newfm", song_id) for song_id in song_ids], user_id=TEST_USER_ID
            )
            return [found["newfm", song_id] for song_id in song_ids]

    return await execute_use_case(find, user_id=TEST_USER_ID)


async def _create(songs: list[Track]) -> CreateConnectorPlaylistResult:
    command = CreateConnectorPlaylistCommand(
        user_id=TEST_USER_ID,
        tracklist=TrackList(tracks=songs),
        playlist_name="Mix",
        connector="newfm",
    )
    return await execute_use_case(
        lambda uow: CreateConnectorPlaylistUseCase().execute(command, uow),
        user_id=TEST_USER_ID,
    )


async def _the_link() -> PlaylistLink:
    async def find(uow: UnitOfWorkProtocol) -> PlaylistLink:
        async with uow:
            [link] = await uow.get_playlist_link_repository().list_by_user_connector(
                TEST_USER_ID, "newfm"
            )
            return link

    return await execute_use_case(find, user_id=TEST_USER_ID)


async def _sync(direction: SyncDirection) -> None:
    command = SyncPlaylistLinkCommand(
        user_id=TEST_USER_ID,
        link_id=(await _the_link()).id,
        direction_override=direction,
        confirmed=True,
    )
    _ = await execute_use_case(
        lambda uow: SyncPlaylistLinkUseCase().execute(command, uow),
        user_id=TEST_USER_ID,
    )


async def _in_mixd() -> str:
    link = await _the_link()

    async def read(uow: UnitOfWorkProtocol) -> str:
        async with uow:
            playlist = await uow.get_playlist_repository().get_playlist_by_id(
                link.playlist_id, user_id=TEST_USER_ID
            )
            return "".join(
                song.connector_track_identifiers["newfm"] for song in playlist.tracks
            )

    return await execute_use_case(read, user_id=TEST_USER_ID)


async def _run_the_source() -> None:
    _ = await playlist_source(
        {"workflow_context": create_workflow_context(user_id=TEST_USER_ID)},
        {"connector": "newfm", "playlist_id": "new1"},
    )


@pytest.mark.parametrize("reader", ["pull", "workflow source"])
async def test_a_read_waits_for_a_push(new_fm: _HalfWay, reader: str):
    """The songs that the push has yet to add would go from mixd's playlist."""
    songs = await _songs("ABCDEFVW")
    _ = await _create(songs[:6])
    new_fm.remote.songs["new1"] = [*"VWCDEF"]
    new_fm.half_done.clear()

    push = asyncio.create_task(_sync(SyncDirection.PUSH))
    await new_fm.half_done.wait()
    if reader == "pull":
        await _sync(SyncDirection.PULL)
    else:
        await _run_the_source()
    await push

    assert new_fm.remote.songs["new1"] == [*"ABCDEF"]
    assert await _in_mixd() == "ABCDEF"


async def test_a_sync_waits_for_a_create(new_fm: _HalfWay):
    """The link is there before the songs. A sync would add them as well."""
    songs = await _songs("ABC")

    create = asyncio.create_task(_create(songs))
    await new_fm.half_done.wait()
    await _sync(SyncDirection.PUSH)
    await create

    assert new_fm.remote.songs["new1"] == [*"ABC"]


async def test_a_push_holds_up_no_other_user(new_fm: _HalfWay):
    """The cached playlist is one row for all users."""
    songs = await _songs("ABCD")
    _ = await _create(songs)
    new_fm.remote.songs["new1"] = [*"DBCA"]
    new_fm.half_done.clear()
    new_fm.go_on = asyncio.Event()
    other = "someone else"

    async def sync(uow: UnitOfWorkProtocol) -> ConnectorPlaylist:
        async with uow:
            return await sync_connector_playlist(
                "newfm", ConnectorPlaylistIdentifier("new1"), uow, user_id=other
            )

    push = asyncio.create_task(_sync(SyncDirection.PUSH))
    await new_fm.half_done.wait()
    try:
        read = await execute_use_case(sync, user_id=other)
        listed = await run_list_connector_playlists(
            user_id=other, connector_name="newfm", force_refresh=True
        )
    finally:
        new_fm.go_on.set()
    await push

    assert read.track_ids == [*"DBCA"]
    assert [p.connector_playlist_identifier for p in listed.playlists] == ["new1"]
    assert new_fm.remote.songs["new1"] == [*"ABCD"]


_P1 = ("newfm", "p1")


class TestTheLock:
    async def test_a_second_writer_is_told_that_another_run_writes(self):
        async with get_session() as first, get_session() as second:
            await ConnectorPlaylistRepository(first).lock_for_write(
                *_P1, user_id=TEST_USER_ID
            )
            _ = await second.execute(text("SET LOCAL lock_timeout = '100ms'"))

            with pytest.raises(PlaylistBusyError) as refused:
                await ConnectorPlaylistRepository(second).lock_for_write(
                    *_P1, user_id=TEST_USER_ID
                )
            await second.rollback()

        assert str(refused.value) == (
            "Another run is writing to this playlist. Try again when it is done."
        )

    async def test_reads_wait_for_a_write_only(self):
        async with get_session() as first, get_session() as second:
            _ = await second.execute(text("SET LOCAL lock_timeout = '100ms'"))
            await ConnectorPlaylistRepository(first).lock_for_read(
                *_P1, user_id=TEST_USER_ID
            )
            await ConnectorPlaylistRepository(second).lock_for_read(
                *_P1, user_id=TEST_USER_ID
            )

            with pytest.raises(PlaylistBusyError):
                await ConnectorPlaylistRepository(second).lock_for_write(
                    *_P1, user_id=TEST_USER_ID
                )
            await second.rollback()

    async def test_another_user_doesnt_wait(self):
        """Who knows only the id of a playlist can't hold up its owner."""
        async with get_session() as first, get_session() as second:
            await ConnectorPlaylistRepository(first).lock_for_write(
                *_P1, user_id="someone else"
            )
            _ = await second.execute(text("SET LOCAL lock_timeout = '100ms'"))

            await ConnectorPlaylistRepository(second).lock_for_write(
                *_P1, user_id=TEST_USER_ID
            )

            # It is set once the lock is there.
            limit = await second.scalar(
                text("SHOW idle_in_transaction_session_timeout")
            )
        assert limit == "30min"

    async def test_it_outlives_a_long_write_but_not_one_that_hangs(self):
        """The database ends a transaction that asks nothing of it for minutes."""
        limit = "SHOW idle_in_transaction_session_timeout"
        async with get_session() as session:
            _ = await session.execute(
                text("SET idle_in_transaction_session_timeout = '200ms'")
            )
            await ConnectorPlaylistRepository(session).lock_for_write(
                *_P1, user_id=TEST_USER_ID
            )
            await asyncio.sleep(0.5)
            assert await session.scalar(text(limit)) == "30min"
            await session.commit()

            assert await session.scalar(text(limit)) == "200ms"
            _ = await session.execute(text("RESET idle_in_transaction_session_timeout"))


async def test_a_push_that_the_database_gave_up_on_says_what_was_written(
    new_fm: _HalfWay, monkeypatch: pytest.MonkeyPatch
):
    """Its transaction ends while it waits for the service, and the lock with it."""
    songs = await _songs("ABC")
    _ = await _create(songs)
    new_fm.remote.songs["new1"] = [*"CA"]
    monkeypatch.setattr(PlaylistConstants, "LONGEST_WRITE", "100ms")

    with pytest.raises(ConnectorSyncError) as ended:
        await _sync(SyncDirection.PUSH)

    assert new_fm.remote.songs["new1"] == [*"ABC"]
    told = "2 of 2 edits were made in 'Mix', then mixd ran into an error of its own."
    assert ended.value.reason == told
    link = await _the_link()
    assert link.last_sync_error is not None
    assert told in link.last_sync_error
