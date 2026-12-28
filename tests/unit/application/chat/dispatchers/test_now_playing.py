"""What the assistant can do with the song that plays."""

from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from src.application.chat.dispatchers import _common, now_playing
from src.application.chat.protocols import ToolContext
from src.application.chat.user_data import strip_user_data
from src.application.tools.registry import execute_confirmed_action, execute_tool
from src.application.use_cases.now_playing import (
    GetNowPlayingResult,
    SteerPlaybackResult,
)
from src.application.use_cases.playing_track import (
    MarkPlayingSongResult,
    MarkPlayingSongUseCase,
    PlayingTrack,
)
from src.domain.entities.playback import Playback, PlayingItem
from src.domain.exceptions import ServiceUnavailableError, ToolExecutionError
from src.infrastructure.connectors.discovery import describe_connector
from tests.fixtures import InMemoryPendingActionStore, make_track

_CTX = ToolContext(user_id="u1")
_SPOTIFY = describe_connector("spotify")
_SONG = PlayingItem(
    kind="song", title="Airbag", artists=("Radiohead",), song_id="airbag-id"
)
_TRACK = make_track(id=UUID(int=5), title="Airbag", artist="Radiohead")


def _plays(monkeypatch: pytest.MonkeyPatch, item: PlayingItem | None) -> AsyncMock:
    playback = Playback(is_playing=True, item=item, progress_ms=9000) if item else None
    read = AsyncMock(
        return_value=GetNowPlayingResult(
            _SPOTIFY, "playing" if playback else "nothing", playback
        )
    )
    monkeypatch.setattr(now_playing, "run_get_now_playing", read)
    return read


@pytest.fixture
def steer(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    steer = AsyncMock(return_value=SteerPlaybackResult("done"))
    monkeypatch.setattr(now_playing, "run_steer_playback", steer)
    return steer


@pytest.fixture
def actions(monkeypatch: pytest.MonkeyPatch) -> InMemoryPendingActionStore:
    store = InMemoryPendingActionStore()
    monkeypatch.setattr(_common, "pending_action_store", store)
    return store


class TestWhatPlays:
    async def test_a_song_comes_with_the_librarys_track(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        _ = _plays(monkeypatch, _SONG)
        find = AsyncMock(return_value=PlayingTrack(_TRACK, "star", ["mood:rainy"]))
        monkeypatch.setattr(now_playing, "run_find_playing_track", find)

        answer = strip_user_data(await execute_tool("query_now_playing", {}, _CTX))

        assert (answer["state"], answer["title"], answer["progress_ms"]) == (
            "playing",
            "Airbag",
            9000,
        )
        track = answer["library_track"]
        assert (track["track_id"], track["preference"], track["tags"]) == (
            str(UUID(int=5)),
            "star",
            ["mood:rainy"],
        )
        find.assert_awaited_once_with("u1", "spotify", "airbag-id")

    async def test_no_answer_about_the_track_is_not_a_no(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        _ = _plays(monkeypatch, _SONG)
        monkeypatch.setattr(
            now_playing,
            "run_find_playing_track",
            AsyncMock(side_effect=ServiceUnavailableError("Spotify gave no answer.")),
        )

        answer = await execute_tool("query_now_playing", {}, _CTX)

        assert "library_track" not in answer
        assert answer["library_track_unknown"] == "Spotify gave no answer."


class TestAPodcast:
    async def test_it_is_shown_without_a_look_in_the_library(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        _ = _plays(monkeypatch, PlayingItem(kind="episode", title="The Pilot"))

        answer = strip_user_data(await execute_tool("query_now_playing", {}, _CTX))

        assert answer == {
            "service": "Spotify",
            "state": "playing",
            "kind": "episode",
            "title": "The Pilot",
            "artists": [],
            "progress_ms": 9000,
            "duration_ms": None,
            "blocked_actions": [],
        }


class TestSteer:
    async def test_a_skip_happens_at_once(
        self, steer: AsyncMock, actions: InMemoryPendingActionStore
    ):
        answer = await execute_tool("steer_playback", {"action": "next"}, _CTX)

        steer.assert_awaited_once_with("u1", "next", None)
        assert answer == {"action": "next", "outcome": "done", "message": None}

    @pytest.mark.parametrize(
        "wrong", [{"action": "stop"}, {"action": "seek"}, {}], ids=str
    )
    async def test_a_command_that_makes_no_sense_is_not_sent(
        self, steer: AsyncMock, wrong: dict[str, str]
    ):
        with pytest.raises(ToolExecutionError):
            _ = await execute_tool("steer_playback", wrong, _CTX)

        steer.assert_not_awaited()


class TestMark:
    async def test_the_mark_goes_to_the_song_that_was_proposed(
        self, monkeypatch: pytest.MonkeyPatch, actions: InMemoryPendingActionStore
    ):
        """The next song has begun when the user says yes."""
        _ = _plays(monkeypatch, _SONG)
        marks = AsyncMock(
            return_value=MarkPlayingSongResult(
                playing=PlayingTrack(_TRACK, None, ["mood:rainy"]),
                before=PlayingTrack(_TRACK, None, []),
            )
        )
        monkeypatch.setattr(MarkPlayingSongUseCase, "execute", marks)

        async def run(factory, user_id: str):
            return await factory(None)

        monkeypatch.setattr(_common, "execute_use_case", run)

        card = await execute_tool("mark_playing_song", {"tag": "mood:rainy"}, _CTX)
        marks.assert_not_awaited()
        _ = _plays(monkeypatch, PlayingItem(kind="song", title="Lucky", song_id="x"))
        action = await actions.claim(UUID(card["action_id"]), "u1")
        done = await execute_confirmed_action(action, "u1")

        command = marks.await_args.args[0]
        assert (command.service, command.song_id) == ("spotify", "airbag-id")
        assert (command.raw_tag, command.preference) == ("mood:rainy", None)
        assert done["track_id"] == str(UUID(int=5))

    @pytest.mark.parametrize(
        "item",
        [None, PlayingItem(kind="episode", title="The Pilot")],
        ids=["nothing", "podcast"],
    )
    async def test_only_a_song_can_be_marked(
        self, monkeypatch: pytest.MonkeyPatch, item: PlayingItem | None
    ):
        _ = _plays(monkeypatch, item)

        with pytest.raises(ToolExecutionError, match="No song plays"):
            _ = await execute_tool("mark_playing_song", {"preference": "star"}, _CTX)

    @pytest.mark.parametrize("marks", [{}, {"tag": "a", "preference": "star"}], ids=str)
    async def test_a_proposal_has_one_mark(self, marks: dict[str, str]):
        with pytest.raises(ToolExecutionError, match="either"):
            _ = await execute_tool("mark_playing_song", marks, _CTX)
