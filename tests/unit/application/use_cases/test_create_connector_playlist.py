"""Creating a playlist on a service, with its twin and its link in mixd."""

from collections.abc import Sequence
from unittest.mock import AsyncMock, MagicMock

from attrs import evolve
import pytest

from src.application.use_cases.create_connector_playlist import (
    CreateConnectorPlaylistCommand,
    CreateConnectorPlaylistUseCase,
)
from src.domain.entities.connector import Capability
from src.domain.entities.playlist import ConnectorPlaylist, Playlist
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorSyncError,
    PlaylistMayExistError,
    TooManyNewSongsError,
)
from tests.fixtures import make_mock_connector_provider, make_mock_uow, make_track
from tests.fixtures.service_playlists import (
    FakePlaylistService,
    RemotePlaylists,
    SongSearch,
)

_ADD_ONLY: frozenset[Capability] = frozenset({"playlist_import", "playlist_export"})


def _song(title: str, *, has_id: bool = True) -> Track:
    return make_track(
        title=title, connector_track_identifiers={"newfm": title} if has_id else {}
    )


class _Library:
    """What mixd has stored, and in which state each commit found the service."""

    def __init__(
        self, service: FakePlaylistService, capabilities: frozenset[Capability]
    ) -> None:
        self.playlists: list[Playlist] = []
        self.cached: list[ConnectorPlaylist] = []
        self.link: PlaylistLink | None = None
        self.writes_at_commit: list[list[str]] = []
        self.entries_written: int | None = None
        self.uow = self._wire(service, capabilities)

    def _wire(
        self, service: FakePlaylistService, capabilities: frozenset[Capability]
    ) -> MagicMock:
        uow = make_mock_uow(
            connector_provider=make_mock_connector_provider(
                service, name="newfm", capabilities=capabilities
            )
        )

        async def save(playlist: Playlist) -> Playlist:
            self.playlists.append(playlist)
            self.link = PlaylistLink(
                playlist_id=playlist.id,
                connector_name="newfm",
                connector_playlist_identifier=playlist.connector_playlist_identifiers[
                    "newfm"
                ],
                sync_direction=SyncDirection.PUSH,
            )
            return playlist

        async def turn(link_id, direction: SyncDirection) -> PlaylistLink:
            assert self.link is not None
            assert self.link.id == link_id
            self.link = evolve(self.link, sync_direction=direction)
            return self.link

        async def cache(playlist: ConnectorPlaylist, *, user_id: str):
            self.cached.append(playlist)
            return playlist

        async def record(_: ConnectorPlaylist, entries: int, *, user_id: str) -> None:
            self.entries_written = entries

        uow.get_connector_playlist_repository().record_write = AsyncMock(
            side_effect=record
        )
        uow.get_playlist_repository().save_playlist = AsyncMock(side_effect=save)
        links = uow.get_playlist_link_repository()
        links.get_links_for_playlist = AsyncMock(side_effect=lambda _: [self.link])
        links.update_link_direction = AsyncMock(side_effect=turn)
        uow.get_connector_playlist_repository().upsert_model = AsyncMock(
            side_effect=cache
        )
        uow.commit = AsyncMock(
            side_effect=lambda: self.writes_at_commit.append([*service.remote.writes])
        )
        return uow


async def _create(
    service: FakePlaylistService,
    songs: Sequence[Track],
    *,
    search: SongSearch | None = None,
    capabilities: frozenset[Capability] = _ADD_ONLY | {"playlist_sync"},
):
    library = _Library(service, capabilities)
    (search or SongSearch()).answer_for(library.uow)
    try:
        result = await CreateConnectorPlaylistUseCase().execute(
            CreateConnectorPlaylistCommand(
                user_id="u1",
                tracklist=TrackList(tracks=list(songs)),
                playlist_name="Mix",
                connector="newfm",
            ),
            library.uow,
        )
    except Exception as error:
        return error, library
    return result, library


async def test_the_songs_go_out_in_order_and_the_missing_ones_are_named():
    service = FakePlaylistService(RemotePlaylists())
    missing = _song("Lull", has_id=False)

    result, library = await _create(
        service, [_song("Airbag"), missing, _song("Creep"), _song("Airbag")]
    )

    assert service.remote.songs == {"new1": ["Airbag", "Creep", "Airbag"]}
    assert [song.title for song in result.changes.added] == [
        "Airbag",
        "Creep",
        "Airbag",
    ]
    assert [song.title for song in result.changes.missing] == ["Lull"]
    # mixd's own playlist keeps the song that the service lacks.
    [playlist] = library.playlists
    assert [song.title for song in playlist.tracks] == [
        "Airbag",
        "Lull",
        "Creep",
        "Airbag",
    ]
    assert library.entries_written == 3


async def test_mixd_knows_the_playlist_before_the_songs_go_out():
    """A run that dies half-way leaves a playlist that the user can find in mixd."""
    service = FakePlaylistService(RemotePlaylists(refused=frozenset({2})))

    error, library = await _create(service, [_song("Airbag")])

    assert isinstance(error, ConnectorSyncError)
    assert "0 of 1 songs were added" in str(error)
    assert "The playlist 'Mix' is there. Running this again makes a second one" in str(
        error
    )
    assert library.writes_at_commit[0] == ["create"]
    assert library.entries_written == 0
    assert library.link is not None
    assert library.link.connector_playlist_identifier == "new1"


@pytest.mark.parametrize(
    ("capabilities", "direction"),
    [
        (_ADD_ONLY, SyncDirection.PULL),
        (_ADD_ONLY | {"playlist_sync"}, SyncDirection.PUSH),
    ],
)
async def test_the_link_pushes_only_where_that_can_work(capabilities, direction):
    _, library = await _create(
        FakePlaylistService(RemotePlaylists()),
        [_song("Airbag")],
        capabilities=capabilities,
    )

    assert library.link is not None
    assert library.link.sync_direction is direction


async def test_nothing_is_created_when_the_service_has_no_song():
    service = FakePlaylistService(RemotePlaylists())

    error, library = await _create(service, [_song("Lull", has_id=False)])

    assert isinstance(error, ConnectorSyncError)
    assert "it has none of the 1 songs" in str(error)
    assert (service.asked, library.playlists) == ([], [])


async def test_nothing_is_created_while_a_lookup_has_no_answer():
    """The song could only be added at the end later, out of its place."""
    service = FakePlaylistService(RemotePlaylists())
    late = _song("Lift", has_id=False)

    error, library = await _create(
        service, [_song("Airbag"), late], search=SongSearch(down=True)
    )

    assert isinstance(error, ConnectorSyncError)
    assert "1 of 2 songs got no answer" in str(error)
    assert (service.asked, library.playlists) == ([], [])


async def test_a_song_that_never_gets_an_answer_doesnt_hold_the_rest_back():
    service = FakePlaylistService(RemotePlaylists())

    result, _ = await _create(
        service,
        [_song("Airbag"), _song("Lift", has_id=False)],
        search=SongSearch(silent=frozenset({"Lift"})),
    )

    assert service.remote.songs == {"new1": ["Airbag"]}
    assert [song.title for song in result.changes.missing] == ["Lift"]


async def test_nothing_is_created_when_no_song_is_there_any_more():
    service = FakePlaylistService(RemotePlaylists(gone=frozenset({"id of Airbag"})))
    song = _song("Airbag").with_connector_track_id("newfm", "id of Airbag")

    error, library = await _create(service, [song])

    assert "it has none of the 1 songs" in str(error)
    assert (service.asked, library.playlists) == ([], [])


async def test_nothing_is_created_above_the_limit():
    """101 songs, where nobody but the user can take one out again."""
    service = FakePlaylistService(RemotePlaylists())

    error, library = await _create(
        service, [_song(f"Song {n}") for n in range(101)], capabilities=_ADD_ONLY
    )

    assert isinstance(error, TooManyNewSongsError)
    assert "101 new songs" in str(error)
    assert (service.asked, library.playlists) == ([], [])


async def test_a_create_without_an_answer_says_to_look():
    service = FakePlaylistService(RemotePlaylists(unanswered=frozenset({1})))

    error, library = await _create(service, [_song("Airbag")])

    assert isinstance(error, PlaylistMayExistError)
    assert library.playlists == []


async def test_a_refused_sign_in_stays_one():
    service = FakePlaylistService(RemotePlaylists())
    service.error = ConnectorAuthRequiredError("newfm", label="New FM")

    error, library = await _create(service, [_song("Airbag")])

    assert isinstance(error, ConnectorAuthRequiredError)
    assert library.playlists == []
