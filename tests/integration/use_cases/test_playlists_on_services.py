"""Playlists on a second service, from the use case down to the database.

"newfm" lists, reads, creates and fills playlists, and can't edit one.
"""

import asyncio

import pytest

from src.application.runner import execute_use_case
from src.application.use_cases.update_connector_playlist import (
    UpdateConnectorPlaylistCommand,
    UpdateConnectorPlaylistResult,
    UpdateConnectorPlaylistUseCase,
)
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.entities.track import Track, TrackList
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from tests.fixtures.db_seeds import commit_mapped_track
from tests.fixtures.service_playlists import (
    FakePlaylistService,
    RemotePlaylists,
    fake_playlists_config,
)
from tests.fixtures.tenants import TEST_USER_ID


class _SlowService(FakePlaylistService):
    """Lets another run in between the read of a playlist and the write to it."""

    async def get_playlist(self, playlist_id: str, *, on_page: object = None):
        found = await super().get_playlist(playlist_id)
        await asyncio.sleep(0.2)
        return found


@pytest.fixture
def new_fm(monkeypatch: pytest.MonkeyPatch) -> FakePlaylistService:
    """Adds the service "newfm" to the registry."""
    service = _SlowService(RemotePlaylists({"p1": ["old"]}))
    registry = discover_connectors() | {"newfm": fake_playlists_config(service)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    return service


async def _songs(*song_ids: str) -> list[Track]:
    async def find(uow: UnitOfWorkProtocol) -> list[Track]:
        async with uow:
            found = await uow.get_connector_repository().find_tracks_by_connectors(
                [("newfm", song_id) for song_id in song_ids], user_id=TEST_USER_ID
            )
            return [found["newfm", song_id] for song_id in song_ids]

    return await execute_use_case(find, user_id=TEST_USER_ID)


async def _append(
    songs: list[Track], playlist: str = "p1"
) -> UpdateConnectorPlaylistResult:
    command = UpdateConnectorPlaylistCommand(
        user_id=TEST_USER_ID,
        connector="newfm",
        connector_playlist_identifier=ConnectorPlaylistIdentifier(playlist),
        new_tracklist=TrackList(tracks=songs),
        append_mode=True,
    )
    return await execute_use_case(
        lambda uow: UpdateConnectorPlaylistUseCase().execute(command, uow),
        user_id=TEST_USER_ID,
    )


@pytest.mark.usefixtures("empty_database")
async def test_two_appends_at_once_add_each_song_once(new_fm: FakePlaylistService):
    """Two workflows can write to one playlist, and nobody could take a copy out."""
    for number, song_id in enumerate(("A", "B")):
        await commit_mapped_track(
            TEST_USER_ID, "newfm", song_id, duration_ms=200_000 + number * 1000
        )
    songs = await _songs("A", "B")

    first, second = await asyncio.gather(_append(songs), _append(songs))

    assert new_fm.remote.songs["p1"] == ["old", "A", "B"]
    assert sorted([len(first.changes.added), len(second.changes.added)]) == [0, 2]


@pytest.mark.usefixtures("empty_database")
async def test_a_playlist_can_be_named_by_its_link(new_fm: FakePlaylistService):
    await commit_mapped_track(TEST_USER_ID, "newfm", "A", duration_ms=200_000)

    result = await _append(await _songs("A"), "https://new.fm/playlist/p1")

    assert result.connector_playlist_identifier == "p1"
    assert new_fm.remote.songs["p1"] == ["old", "A"]
