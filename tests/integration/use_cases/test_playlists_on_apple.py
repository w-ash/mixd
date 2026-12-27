"""A workflow's playlist in Apple Music, from the step down to Apple's API.

Nothing can be taken out of a playlist there, so each case is about a wrong write that
would stay.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.runner import execute_use_case
from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases.import_connector_playlist_as_canonical import (
    run_import_connector_playlists_as_canonical,
)
from src.application.workflows.context import create_workflow_context
from src.application.workflows.nodes.destination import (
    create_playlist,
    update_playlist,
)
from src.domain.entities.playlist import Playlist
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import TooManyNewSongsError
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from tests.fixtures.factories import make_connector_track
from tests.fixtures.service_playlists import SERVICE_PLAYLISTS, RemotePlaylists
from tests.fixtures.tenants import TEST_USER_ID

pytestmark = pytest.mark.usefixtures("empty_database")


@pytest.fixture
def apple(monkeypatch: pytest.MonkeyPatch) -> RemotePlaylists:
    """The user's Apple Music account."""
    remote = RemotePlaylists({"p.1": ["100"]})
    connectors = discover_connectors()
    config = connectors["apple"] | {
        "factory": lambda: SERVICE_PLAYLISTS["apple"](remote)
    }
    registry = connectors | {"apple": config}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    return remote


async def _library(remote: RemotePlaylists, *song_ids: str) -> list[Track]:
    """The user's songs in mixd, known under Apple's ids."""
    records = [
        make_connector_track(
            song_id,
            "apple",
            title=f"Song {song_id}",
            artist="Radiohead",
            isrc=remote.isrc(song_id),
            duration_ms=200_000,
        )
        for song_id in song_ids
    ]

    async def ingest(uow: UnitOfWorkProtocol) -> list[Track]:
        async with uow:
            songs = await TrackResolutionService().ingest(
                "apple", records, uow, user_id=TEST_USER_ID
            )
            await uow.commit()
            return songs

    return await execute_use_case(ingest, user_id=TEST_USER_ID)


async def _step(node, songs: list[Track], **config: object):
    """Run one destination step on these songs."""
    context = {
        "workflow_context": create_workflow_context(user_id=TEST_USER_ID),
        "tracklist": TrackList(tracks=songs),
    }
    result = await node(context, {"connector": "apple", **config})
    return result.get("node_details", {}).get("playlist_changes")


async def test_a_second_run_adds_only_what_is_new(apple: RemotePlaylists):
    """Also where Apple shows a song under another id than the one it was sent."""
    apple.shown_as = {"102": "902"}
    apple.isrcs = {"902": apple.isrc("102")}
    songs = await _library(apple, "101", "102", "103")
    step = {"playlist_id": "p.1", "append": True}

    await _step(update_playlist, songs[:2], **step)
    assert apple.songs["p.1"] == ["100", "101", "902"]

    changes = await _step(update_playlist, songs, **step)

    assert apple.songs["p.1"] == ["100", "101", "902", "103"]
    assert [song["title"] for song in changes["tracks_added"]] == ["Song 103"]


@pytest.mark.parametrize(
    ("node", "config"),
    [
        (update_playlist, {"playlist_id": "p.1", "append": True}),
        (create_playlist, {"name": "Mix"}),
    ],
    ids=["update", "create"],
)
async def test_a_step_above_its_limit_writes_nothing(
    apple: RemotePlaylists, node, config: dict[str, object]
):
    songs = await _library(apple, "101", "102", "103")

    with pytest.raises(TooManyNewSongsError, match="3 new songs to Apple Music"):
        await _step(node, songs, **config, max_new_songs=2)
    assert apple.writes == []

    await _step(node, songs, **config, max_new_songs=3)
    assert "add" in apple.writes


async def test_a_new_playlist_gets_the_songs_that_apple_still_has(
    apple: RemotePlaylists,
):
    apple.gone = frozenset({"102"})
    songs = await _library(apple, "101", "102", "103")

    changes = await _step(create_playlist, songs, name="Mix")

    assert list(apple.names.values()) == ["Mix"]
    [playlist_id] = apple.names
    assert apple.songs[playlist_id] == ["101", "103"]
    assert [song["title"] for song in changes["tracks_missing"]] == ["Song 102"]


async def test_an_entry_that_is_no_catalog_song_keeps_its_place(
    apple: RemotePlaylists, db_session: AsyncSession
):
    """Stored as a song of Apple's, its library id would go out as a catalog id."""
    apple.songs["p.1"] = ["101", "i.own", "102"]

    [outcome] = (
        await run_import_connector_playlists_as_canonical(
            TEST_USER_ID, "apple", [ConnectorPlaylistIdentifier("p.1")]
        )
    ).succeeded

    async def read(uow: UnitOfWorkProtocol) -> Playlist:
        async with uow:
            return await uow.get_playlist_repository().get_playlist_by_id(
                outcome.canonical_playlist_id, user_id=TEST_USER_ID
            )

    playlist = await execute_use_case(read, user_id=TEST_USER_ID)
    assert [
        entry.track.title if entry.track else entry.connector_track_ref.title
        for entry in playlist.entries
    ] == ["Song 101", "Song i.own", "Song 102"]
    assert playlist.unresolved_count == 1
    stored = await db_session.scalars(
        text(
            "SELECT connector_track_identifier FROM connector_tracks"
            " WHERE connector_name = 'apple' ORDER BY 1"
        )
    )
    assert stored.all() == ["101", "102"]
