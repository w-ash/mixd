"""Tools for what the user plays right now: read it and steer it.

``steer_playback`` acts at once, because it changes nothing in mixd and the user can
take it back in a moment.
"""

from collections.abc import Mapping
from typing import Final

from src.application.chat.dispatchers._common import (
    opt_int,
    require_str,
    user_text,
)
from src.application.chat.protocols import ToolContext
from src.application.use_cases.now_playing import (
    run_get_now_playing,
    run_steer_playback,
)
from src.domain.entities.playback import PlaybackAction
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import (
    ToolExecutionError,
)

_ACTIONS: Final[Mapping[str, PlaybackAction]] = {
    "pause": "pause",
    "resume": "resume",
    "next": "next",
    "previous": "previous",
    "seek": "seek",
}

QUERY_NOW_PLAYING_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

STEER_PLAYBACK_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": list(_ACTIONS),
            "description": "What to do on the device that plays.",
        },
        "position_ms": {
            "type": "integer",
            "description": (
                "seek: where to go in the song, in milliseconds from its start. A"
                " position past the end starts the next song."
            ),
        },
    },
    "required": ["action"],
    "additionalProperties": False,
}


async def handle_query_now_playing(
    _tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """What plays, on any of the user's devices."""
    now = await run_get_now_playing(ctx.user_id)
    result: JsonDict = {"service": now.service.display_name, "state": now.state}
    if now.message:
        result["message"] = now.message
    if now.retry_after_seconds is not None:
        result["retry_after_seconds"] = now.retry_after_seconds
    if now.playback is None:
        return result
    item = now.playback.item
    result |= {
        "kind": item.kind,
        "title": user_text(item.title),
        "artists": [user_text(artist) for artist in item.artists],
        "progress_ms": now.playback.progress_ms,
        "duration_ms": item.duration_ms,
        "blocked_actions": sorted(now.playback.blocked_actions),
    }
    return result


async def handle_steer_playback(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Send one command to the user's device, and say how it ended."""
    action = _ACTIONS.get(require_str(tool_input, "action"))
    if action is None:
        raise ToolExecutionError(f"'action' must be one of: {', '.join(_ACTIONS)}")
    position_ms = None
    if action == "seek":
        if tool_input.get("position_ms") is None:
            raise ToolExecutionError("A seek needs 'position_ms'")
        position_ms = opt_int(
            tool_input, "position_ms", default=0, minimum=0, maximum=None
        )
    result = await run_steer_playback(ctx.user_id, action, position_ms)
    return {"action": action, "outcome": result.outcome, "message": result.message}


SPECS: list[dict[str, object]] = [
    {
        "name": "query_now_playing",
        "description": (
            "Call this when the user asks about the song that plays right now, or"
            " says 'this song'. It gives the song, podcast or advert on any of their"
            " devices, and how far it is."
            " Don't call it over and over to wait for the next song."
        ),
        "input_schema": QUERY_NOW_PLAYING_INPUT_SCHEMA,
        "dispatch": handle_query_now_playing,
        "use_cases": ("GetNowPlayingUseCase",),
        "kind": "read",
    },
    {
        "name": "steer_playback",
        "description": (
            "Call this only when the user asks to pause, resume, skip, go back or"
            " seek. It acts on their device at once, without a confirmation. Send it"
            " once: 'no_answer' means that it may have worked, so read"
            " query_now_playing instead of sending it again. For any other outcome"
            " than 'done', tell the user what 'message' says."
        ),
        "input_schema": STEER_PLAYBACK_INPUT_SCHEMA,
        "dispatch": handle_steer_playback,
        "use_cases": ("SteerPlaybackUseCase",),
        "kind": "control",
        "parallel_safe": False,
    },
]
