"""What the assistant can do with the song that plays."""

from unittest.mock import AsyncMock

import pytest

from src.application.chat.dispatchers import now_playing
from src.application.chat.protocols import ToolContext
from src.application.chat.user_data import strip_user_data
from src.application.tools.registry import execute_tool
from src.application.use_cases.now_playing import (
    GetNowPlayingResult,
    SteerPlaybackResult,
)
from src.domain.entities.playback import Playback, PlayingItem
from src.domain.exceptions import ToolExecutionError
from src.infrastructure.connectors.discovery import describe_connector

_CTX = ToolContext(user_id="u1")
_SPOTIFY = describe_connector("spotify")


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
    async def test_a_skip_happens_at_once(self, steer: AsyncMock):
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
