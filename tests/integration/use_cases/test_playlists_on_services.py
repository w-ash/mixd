"""Playlists on a second service, from the use case down to the database.

"newfm" lists, reads, creates and fills playlists, and can't edit one.
"""

import asyncio

import pytest

from src.application.runner import execute_use_case
from src.application.use_cases.apply_playlist_assignments import (
    run_apply_playlist_assignments,
)
from src.application.use_cases.update_connector_playlist import (
    UpdateConnectorPlaylistCommand,
    UpdateConnectorPlaylistResult,
    UpdateConnectorPlaylistUseCase,
)
from src.domain.entities.playlist_assignment import PlaylistAssignment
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


@pytest.mark.usefixtures("empty_database")
async def test_a_tag_rule_goes_by_the_service_of_its_playlist(
    new_fm: FakePlaylistService,
):
    """Nobody says which service is meant, because the playlist belongs to one."""
    await commit_mapped_track(TEST_USER_ID, "newfm", "old", duration_ms=200_000)
    [song] = await _songs("old")

    async def rule(uow: UnitOfWorkProtocol) -> PlaylistAssignment:
        async with uow:
            playlist = await uow.get_connector_playlist_repository().upsert_model(
                await new_fm.get_playlist("p1"), user_id=TEST_USER_ID
            )
            [
                stored
            ] = await uow.get_playlist_assignment_repository().create_assignments(
                [
                    PlaylistAssignment.create(
                        user_id=TEST_USER_ID,
                        connector_playlist_id=playlist.id,
                        action_type="add_tag",
                        raw_action_value="mood:late",
                    )
                ],
                user_id=TEST_USER_ID,
            )
            await uow.commit()
            return stored

    _ = await execute_use_case(rule, user_id=TEST_USER_ID)

    applied = await run_apply_playlist_assignments(user_id=TEST_USER_ID)

    assert (applied.assignments_processed, applied.tags_applied) == (1, 1)
    assert applied.skipped == []

    async def tags(uow: UnitOfWorkProtocol) -> list[str]:
        async with uow:
            found = await uow.get_tag_repository().get_tags(
                [song.id], user_id=TEST_USER_ID
            )
            return [tag.tag for tag in found[song.id]]

    assert await execute_use_case(tags, user_id=TEST_USER_ID) == ["mood:late"]
