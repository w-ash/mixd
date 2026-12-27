"""The write path of a service's playlist, against a service that keeps its songs.

The songs' ids and the service's state are in memory. What each real adapter does with
the writes is in ``tests/integration/test_connector_contracts.py``.
"""

from collections.abc import Mapping, Sequence
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.application.services.connector_push import push_tracklist_to_connector
from src.domain.entities.connector import Capability
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorSyncError,
    PlaylistNotEditableError,
    TooManyNewSongsError,
)
from tests.fixtures import make_mock_connector_provider, make_mock_uow, make_track
from tests.fixtures.service_playlists import (
    UNREADABLE,
    FakePlaylistService,
    RemotePlaylists,
    SongSearch,
)

_EDITABLE: frozenset[Capability] = frozenset({
    "playlist_import",
    "playlist_export",
    "playlist_sync",
})
_ADD_ONLY: frozenset[Capability] = frozenset({"playlist_import", "playlist_export"})


def _song(song_id: str, *, isrc: str | None = None, has_id: bool = True) -> Track:
    return make_track(
        title=f"Song {song_id}",
        isrc=isrc,
        connector_track_identifiers={"newfm": song_id} if has_id else {},
    )


def _songs(ids: str) -> dict[str, Track]:
    return {song_id: _song(song_id) for song_id in ids}


def _uow(
    service: FakePlaylistService,
    known: Mapping[str, Track],
    capabilities: frozenset[Capability] = _EDITABLE,
) -> MagicMock:
    """mixd knows the songs in ``known`` by the service's id."""
    uow = make_mock_uow(
        connector_provider=make_mock_connector_provider(
            service, name="newfm", capabilities=capabilities
        )
    )

    async def find(tuples: Sequence[tuple[str, str]], *, user_id: str):
        return {pair: known[pair[1]] for pair in tuples if pair[1] in known}

    uow.get_connector_repository().find_tracks_by_connectors = AsyncMock(
        side_effect=find
    )
    return uow


async def _push(
    remote: RemotePlaylists | FakePlaylistService,
    songs: Sequence[Track],
    known: Mapping[str, Track],
    *,
    capabilities: frozenset[Capability] = _EDITABLE,
    search: SongSearch | None = None,
    **options,
):
    """Push to playlist ``p1``. By default a search there finds nothing."""
    service = (
        FakePlaylistService(remote) if isinstance(remote, RemotePlaylists) else remote
    )
    uow = _uow(service, known, capabilities)
    (search or SongSearch()).answer_for(uow)
    return await push_tracklist_to_connector(
        "newfm",
        ConnectorPlaylistIdentifier("p1"),
        TrackList(tracks=list(songs)),
        uow,
        user_id="u1",
        **options,
    )


def _titles(songs: Sequence[Track]) -> list[str]:
    return [song.title for song in songs]


class TestReplace:
    async def test_entries_that_mixd_doesnt_know_stay_and_count(self):
        """A song behind one of them would else be aimed at one place too early."""
        remote = RemotePlaylists({"p1": [UNREADABLE, "x", *"ABC"]})
        songs = _songs("ABCD")

        result = await _push(remote, [songs[s] for s in "CAD"], songs)

        ended = remote.songs["p1"]
        assert [song for song in ended if song in songs] == [*"CAD"]
        assert sorted(ended) == sorted([UNREADABLE, "x", *"CAD"])
        assert _titles(result.changes.added) == ["Song D"]
        assert _titles(result.changes.removed) == ["Song B"]
        assert result.changes.moved == 1
        assert result.snapshot_id == "after"

    async def test_one_copy_less_is_one_change(self):
        """The service loses both copies and gets one again. The user sees one go."""
        remote = RemotePlaylists({"p1": [*"ABA"]})
        songs = _songs("AB")

        result = await _push(remote, [songs["A"], songs["B"]], songs)

        assert remote.songs["p1"] == [*"AB"]
        assert remote.writes == ["remove", "remove", "add"]
        assert _titles(result.changes.removed) == ["Song A"]
        assert (result.changes.added, result.changes.moved) == ([], 0)

    async def test_an_equal_playlist_gets_no_write(self):
        remote = RemotePlaylists({"p1": [*"AB"]})
        songs = _songs("AB")

        result = await _push(remote, [*songs.values()], songs)

        assert remote.writes == []
        assert result.changes.total == 0

    async def test_a_song_that_is_there_under_another_id_stays(self):
        remote = RemotePlaylists({"p1": ["old A", "B"]})
        songs = _songs("AB")

        await _push(
            remote, [songs["B"], songs["A"]], {"old A": songs["A"], "B": songs["B"]}
        )

        assert remote.songs["p1"] == ["B", "old A"]

    async def test_a_song_that_the_service_doesnt_have_is_named(self):
        remote = RemotePlaylists({"p1": ["A"]})
        songs = _songs("AB")

        result = await _push(
            remote, [_song("M", has_id=False), songs["B"], songs["A"]], songs
        )

        assert remote.songs["p1"] == [*"BA"]
        assert _titles(result.changes.missing) == ["Song M"]

    async def test_a_search_without_an_answer_leaves_the_playlist_as_it_is(self):
        """The songs that stay would else be taken for all that there are."""
        remote = RemotePlaylists({"p1": [*"ABC"]})
        songs = _songs("ABC")

        with pytest.raises(ConnectorSyncError, match=r"1 of 2 songs got no answer"):
            await _push(
                remote,
                [songs["A"], _song("U", has_id=False)],
                songs,
                search=SongSearch(down=True),
            )

        assert remote.writes == []

    async def test_it_isnt_emptied_when_the_service_has_none_of_the_songs(self):
        remote = RemotePlaylists({"p1": [*"ABC"]})

        with pytest.raises(ConnectorSyncError, match="it has none of the 2 songs"):
            await _push(
                remote,
                [_song("M", has_id=False), _song("N", has_id=False)],
                _songs("ABC"),
            )

        assert remote.writes == []

    async def test_a_song_that_never_gets_an_answer_doesnt_hold_the_rest_back(self):
        """The service answers for a song that it has, so it is not down."""
        remote = RemotePlaylists({"p1": ["A"]})
        songs = _songs("AB")
        search = SongSearch(silent=frozenset({"Song U"}))

        result = await _push(
            remote,
            [_song("U", has_id=False), songs["B"], songs["A"]],
            songs,
            search=search,
        )

        assert remote.songs["p1"] == [*"BA"]
        assert _titles(result.changes.missing) == ["Song U"]
        assert search.asked == [["Song U"], ["Song B"], ["Song U"]]

    async def test_a_song_that_is_there_needs_no_answer(self):
        """The playlist says which id it has."""
        remote = RemotePlaylists({"p1": [*"AB"]})
        songs = _songs("AB")
        without_id = make_track(id=songs["B"].id, title="Song B")

        await _push(
            remote, [without_id, songs["A"]], songs, search=SongSearch(down=True)
        )

        assert remote.songs["p1"] == [*"BA"]

    async def test_an_edit_that_fails_ends_the_push(self):
        remote = RemotePlaylists({"p1": [*"ABC"]}, refused=frozenset({2}))
        songs = _songs("ABC")

        with pytest.raises(ConnectorSyncError, match="1 of 3 edits were made"):
            await _push(remote, [], songs)

        assert remote.songs["p1"] == [*"AB"]


class TestAppend:
    async def test_only_what_is_not_there_is_added_once(self):
        """It can be there by its id, as the same song in mixd, or by its ISRC."""
        remote = RemotePlaylists({"p1": ["A", "old B", "other C"]})
        service = FakePlaylistService(remote)
        service.isrcs = {"other C": "GBAYE9300003"}
        songs = _songs("ABDE") | {"C": _song("C", isrc="GBAYE9300003")}
        twin = _song("E2", isrc="GBAYE9300005")
        first = _song("E1", isrc="GBAYE9300005")

        result = await _push(
            service,
            [songs["A"], songs["B"], songs["C"], songs["D"], songs["D"], first, twin],
            {"old B": songs["B"]},
            append_mode=True,
        )

        assert remote.songs["p1"] == ["A", "old B", "other C", "D", "E1"]
        assert _titles(result.changes.added) == ["Song D", "Song E1"]

    async def test_a_song_is_there_by_the_isrc_that_mixd_knows(self):
        """The service says none for a song that has left it."""
        remote = RemotePlaylists({"p1": ["old"]})
        there = _song("old", isrc="GBAYE9300009")
        same = _song("new", isrc="GBAYE9300009")

        await _push(remote, [same], {"old": there}, append_mode=True)

        assert remote.songs["p1"] == ["old"]

    async def test_a_song_without_an_id_is_named_and_the_rest_is_added(self):
        remote = RemotePlaylists({"p1": []})
        songs = _songs("A")
        missing, unanswered = _song("M", has_id=False), _song("U", has_id=False)

        result = await _push(
            remote,
            [missing, unanswered, songs["A"]],
            songs,
            # The service is down now and then: a song that it has got no answer too.
            search=SongSearch(silent=frozenset({"Song U", "Song A"})),
            append_mode=True,
        )

        assert remote.songs["p1"] == ["A"]
        assert _titles(result.changes.missing) == ["Song M"]
        assert _titles(result.changes.unanswered) == ["Song U"]

    async def test_a_batch_that_got_no_answer_but_arrived_isnt_sent_again(self):
        remote = RemotePlaylists({"p1": ["A"]}, unanswered=frozenset({2}))
        service = FakePlaylistService(remote)
        service.batch_size = 2
        songs = _songs("ABCDEFG")

        await _push(service, [*songs.values()], songs, append_mode=True)

        assert remote.songs["p1"] == [*"ABCDEFG"]
        assert remote.writes == ["add", "add", "add"]

    async def test_it_stops_when_nobody_can_tell_whether_a_batch_arrived(self):
        remote = RemotePlaylists({"p1": []}, unanswered=frozenset({2}))
        service = FakePlaylistService(remote)
        service.batch_size = 2
        songs = _songs("ABCDEF")
        read = service.get_playlist

        async def reads_late(playlist_id: str, *, on_page: object = None):
            """The service shows the songs of the first batch only."""
            if len(remote.writes) == 2:
                remote.songs[playlist_id] = remote.songs[playlist_id][:2]
            return await read(playlist_id)

        service.get_playlist = reads_late

        with pytest.raises(
            ConnectorSyncError,
            match=(
                r"2 of 6 songs were added to 'p1', then it gave no answer\."
                r" Up to 2 more may be there\. Look at the playlist before"
            ),
        ):
            await _push(service, [*songs.values()], songs, append_mode=True)

        assert remote.writes == ["add", "add"]

    async def test_a_song_that_has_left_the_service_is_named_and_not_sent(self):
        """Its id is still in mixd. The service would refuse it, or keep a dead entry."""
        remote = RemotePlaylists({"p1": []}, gone=frozenset("B"))
        service = FakePlaylistService(remote)
        service.silent_about = frozenset("C")
        songs = _songs("ABCD")

        result = await _push(service, [*songs.values()], songs, append_mode=True)

        assert remote.songs["p1"] == [*"AD"]
        assert _titles(result.changes.added) == ["Song A", "Song D"]
        assert _titles(result.changes.missing) == ["Song B"]
        assert _titles(result.changes.unanswered) == ["Song C"]

    async def test_a_playlist_that_takes_no_songs_gets_none(self):
        remote = RemotePlaylists({"p1": []}, closed=frozenset({"p1"}))
        songs = _songs("A")

        with pytest.raises(ConnectorSyncError, match="songs can't be added to 'p1'"):
            await _push(remote, [songs["A"]], songs, append_mode=True)

        assert remote.writes == []


class TestTheLimit:
    """Only for a service that keeps what it was sent: the user can't undo it."""

    async def test_more_new_songs_than_the_step_may_send_are_none(self):
        remote = RemotePlaylists({"p1": ["A"]})
        songs = _songs("ABCD")

        with pytest.raises(TooManyNewSongsError, match=r"add 3 new songs.* may add 2"):
            await _push(
                remote,
                [*songs.values()],
                songs,
                capabilities=_ADD_ONLY,
                append_mode=True,
                max_new_songs=2,
            )

        assert remote.writes == []

    async def test_songs_that_are_there_or_gone_dont_count(self):
        remote = RemotePlaylists({"p1": ["A"]}, gone=frozenset("B"))
        songs = _songs("ABCD")

        await _push(
            remote,
            [*songs.values()],
            songs,
            capabilities=_ADD_ONLY,
            append_mode=True,
            max_new_songs=2,
        )

        assert remote.songs["p1"] == [*"ACD"]

    async def test_a_service_that_can_remove_songs_has_none(self):
        remote = RemotePlaylists({"p1": []})
        songs = _songs("ABC")

        await _push(remote, [*songs.values()], songs, append_mode=True, max_new_songs=1)

        assert remote.songs["p1"] == [*"ABC"]


class TestWhatAServiceCantDo:
    @pytest.mark.parametrize(
        "options",
        [
            pytest.param({}, id="replace"),
            pytest.param({"append_mode": True, "name": "New"}, id="rename"),
            pytest.param({"append_mode": True, "description": "x"}, id="describe"),
        ],
    )
    async def test_it_is_refused_before_any_request(self, options: dict):
        service = FakePlaylistService(RemotePlaylists({"p1": ["A"]}))

        with pytest.raises(PlaylistNotEditableError, match="Newfm can take new songs"):
            await _push(service, [_song("B")], {}, capabilities=_ADD_ONLY, **options)

        assert service.asked == []

    async def test_it_still_takes_new_songs(self):
        remote = RemotePlaylists({"p1": ["A"]})
        songs = _songs("AB")

        await _push(
            remote,
            [songs["B"]],
            songs,
            capabilities=_ADD_ONLY,
            append_mode=True,
        )

        assert remote.songs["p1"] == [*"AB"]


async def test_a_refused_sign_in_says_so():
    service = FakePlaylistService(RemotePlaylists({"p1": ["A"]}))
    service.error = ConnectorAuthRequiredError("newfm", label="New FM")

    with pytest.raises(ConnectorAuthRequiredError, match="Reconnect"):
        await _push(service, [_song("B")], {})


async def test_a_rename_that_fails_says_that_the_songs_are_there():
    remote = RemotePlaylists({"p1": ["A"]}, refused=frozenset({2}))
    songs = _songs("AB")

    with pytest.raises(
        ConnectorSyncError, match=r"1 of 1 edits were made in 'p1', then"
    ):
        await _push(remote, [*songs.values()], songs, name="Fresh")

    assert remote.songs["p1"] == [*"AB"]


async def test_a_sign_in_that_ends_says_what_is_there_and_to_reconnect():
    remote = RemotePlaylists({"p1": []})
    service = _EndsAfterOneWrite(remote)
    service.batch_size = 2
    songs = _songs("ABCDE")

    with pytest.raises(
        ConnectorAuthRequiredError,
        match=r"^2 of 5 songs were added to 'p1'\. .*Reconnect it in Settings",
    ):
        await _push(service, [*songs.values()], songs, append_mode=True)


class _EndsAfterOneWrite(FakePlaylistService):
    """The user's sign-in ends after the first request."""

    def _write(self, kind: str) -> str | None:
        if self.remote.writes:
            self.error = ConnectorAuthRequiredError("newfm", label="New FM")
        return super()._write(kind)


async def test_a_name_goes_out_after_the_songs():
    remote = RemotePlaylists({"p1": ["A"]})
    songs = _songs("AB")

    await _push(remote, [*songs.values()], songs, name="Fresh")

    assert remote.writes == ["add", "rename"]
    assert remote.names["p1"] == "Fresh"
