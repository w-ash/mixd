"""The planner of playlist edits, against a list that applies them one by one."""

from collections.abc import Sequence
from uuid import UUID

from hypothesis import given, strategies as st
import pytest

from src.domain.playlist.edits import (
    PlaylistEdit,
    PlaylistEditType,
    PlaylistSlot,
    plan_playlist_edits,
    plan_whole_song_edits,
)

# "?" is an entry that mixd doesn't know.
_CURRENT = st.text(alphabet="ABCDEF?", max_size=12)
_TARGET = st.text(alphabet="ABCDEFGH", max_size=12)


def _slot(song: str, song_id: str | None = None) -> PlaylistSlot:
    return PlaylistSlot(UUID(int=ord(song)), song_id or song)


def _slots(songs: str) -> list[PlaylistSlot]:
    return [_slot(song) for song in songs]


def _plan(current: str, target: str) -> list[PlaylistEdit]:
    return plan_playlist_edits(
        [None if song == "?" else _slot(song) for song in current], _slots(target)
    )


def _apply(current: str, edits: Sequence[PlaylistEdit]) -> str:
    """Do each edit on the list that the ones before it left."""
    songs = list(current)
    for edit in edits:
        match edit.type:
            case PlaylistEditType.REMOVE:
                assert songs.pop(edit.position) == edit.song_id
            case PlaylistEditType.ADD:
                assert 0 <= edit.position <= len(songs)
                songs.insert(edit.position, edit.song_id)
            case PlaylistEditType.MOVE:
                assert edit.from_position is not None
                assert songs.pop(edit.from_position) == edit.song_id
                songs.insert(edit.position, edit.song_id)
    return "".join(songs)


@given(current=_CURRENT, target=_TARGET)
def test_random_lists_end_as_the_target(current: str, target: str) -> None:
    ended = _apply(current, _plan(current, target))

    assert ended.replace("?", "") == target
    assert ended.count("?") == current.count("?")


@given(current=_CURRENT, target=_TARGET)
def test_a_removal_takes_every_copy_of_its_song(current: str, target: str) -> None:
    """A service can take a removal of one copy for one of them all."""
    edits = plan_whole_song_edits(
        [None if song == "?" else _slot(song) for song in current], _slots(target)
    )

    removals = [edit for edit in edits if edit.type is PlaylistEditType.REMOVE]
    assert edits[: len(removals)] == removals
    left = _apply(current, removals)
    assert {edit.song_id for edit in removals}.isdisjoint(left)
    ended = _apply(current, edits)
    assert ended.replace("?", "") == target
    assert ended.count("?") == current.count("?")


@pytest.mark.parametrize(
    ("current", "target", "kinds"),
    [
        pytest.param("ABC", "ABC", "", id="nothing to do"),
        pytest.param("?A?B", "AB", "", id="unknown entries are no change"),
        pytest.param("ABC", "BCA", "m", id="the first goes last"),
        pytest.param("ABCDE", "EBCDA", "mm", id="the ends swap"),
        pytest.param("ABCDE", "EDCBA", "mmmm", id="a reversal keeps one"),
        pytest.param("?ABC", "AC", "r", id="a removal behind an unknown entry"),
        pytest.param("ABAB", "AB", "rr", id="copies go one by one"),
        pytest.param("AB", "AXYB", "aa", id="two in the middle"),
        pytest.param("ABC", "", "rrr", id="all go"),
        pytest.param("", "AAB", "aaa", id="from nothing"),
        pytest.param("ABC", "CXA", "ram", id="one of each"),
    ],
)
def test_no_edit_is_wasted(current: str, target: str, kinds: str) -> None:
    edits = _plan(current, target)

    assert sorted(edit.type.value[0] for edit in edits) == sorted(kinds)
    if "?" not in current:
        assert _apply(current, edits) == target


def test_a_song_goes_by_the_id_that_it_has_there() -> None:
    """The playlist can hold another release of the song than mixd would add."""
    edits = plan_playlist_edits(
        [_slot(song, f"old {song}") for song in "ABCD"],
        [_slot(song, f"new {song}") for song in "DABE"],
    )

    assert [(edit.type.value, edit.song_id) for edit in edits] == [
        ("remove", "old C"),
        ("move", "old D"),
        ("add", "new E"),
    ]


def test_removals_run_from_the_back() -> None:
    """So that their positions hold for one request with all of them."""
    positions = [edit.position for edit in _plan("ABCDE", "BD")]

    assert positions == [4, 2, 0]


@pytest.mark.slow
def test_a_reversal_of_the_longest_playlist() -> None:
    """Spotify holds 10,000 songs. All but one of them have to move."""
    slots = [PlaylistSlot(UUID(int=i), str(i)) for i in range(10_000)]

    edits = plan_playlist_edits(slots, slots[::-1])

    assert len(edits) == 9_999
