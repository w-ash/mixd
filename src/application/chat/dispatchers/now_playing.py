"""Tools for what the user plays right now: read it, steer it, mark the song.

``steer_playback`` acts at once, because it changes nothing in mixd and the user can
take it back in a moment. A mark changes the library, so it waits for a yes, and it
goes to the song that played when it was proposed.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final

from src.application.chat.dispatchers._common import (
    RATINGS_IN_WORDS,
    commit,
    confirmed,
    opt_int,
    opt_preference,
    opt_str,
    project_track,
    propose_action,
    require_choice,
    require_str,
    user_text,
)
from src.application.chat.dispatchers._targets import quoted
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.chat.user_data import wrap
from src.application.use_cases.now_playing import (
    run_get_now_playing,
    run_steer_playback,
)
from src.application.use_cases.playing_track import (
    MarkPlayingSongCommand,
    MarkPlayingSongUseCase,
    run_find_playing_track,
)
from src.domain.entities.playback import PlaybackAction
from src.domain.entities.preference import PREFERENCE_STATES
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ServiceUnavailableError,
    ToolExecutionError,
)

_ACTIONS: Final[tuple[PlaybackAction, ...]] = (
    "pause",
    "resume",
    "next",
    "previous",
    "seek",
)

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

MARK_PLAYING_SONG_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "tag": {"type": "string", "description": "The tag to add."},
        "preference": {
            "type": "string",
            "enum": list(PREFERENCE_STATES),
            "description": (
                f"The rating: {RATINGS_IN_WORDS}. 'skip' only if the user rates the "
                "song: 'skip this' alone means the next song (steer_playback)."
            ),
        },
    },
    "additionalProperties": False,
}


async def handle_query_now_playing(
    _tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """What plays, and the library's track for it if it is a song."""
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
    if item.song_id is None:
        return result
    try:
        playing = await run_find_playing_track(
            ctx.user_id, now.service.name, item.song_id
        )
    except (ServiceUnavailableError, ConnectorActionRequiredError) as error:
        # Not known is something else than not there.
        result["library_track_unknown"] = str(error)
        return result
    result["library_track"] = (
        project_track(playing.track, preference=playing.preference, tags=playing.tags)
        if playing
        else None
    )
    return result


async def handle_steer_playback(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Send one command to the user's device, and say how it ended."""
    action = require_choice(tool_input, "action", _ACTIONS)
    position_ms = None
    if action == "seek":
        if tool_input.get("position_ms") is None:
            raise ToolExecutionError("A seek needs 'position_ms'")
        position_ms = opt_int(
            tool_input, "position_ms", default=0, minimum=0, maximum=None
        )
    result = await run_steer_playback(ctx.user_id, action, position_ms)
    return {"action": action, "outcome": result.outcome, "message": result.message}


async def handle_mark_playing_song(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose a tag or a rating for the song that plays right now."""
    tag = opt_str(tool_input, "tag")
    preference = opt_preference(tool_input, "preference")
    if (not tag) == (preference is None):
        raise ToolExecutionError("Give either 'tag' or 'preference'")
    now = await run_get_now_playing(ctx.user_id)
    if now.playback is None or now.playback.item.song_id is None:
        raise ToolExecutionError(
            now.message or "No song plays right now that could be tagged or rated."
        )
    item = now.playback.item
    title = quoted(item.title)
    details: JsonDict = {
        "service": now.service.name,
        "song_id": item.song_id,
        "tag": tag or None,
        "preference": preference,
        "changes": [f"The song is {title} by {wrap(', '.join(item.artists))}"],
    }
    if tag:
        description, label = f"Tag {title} with {quoted(tag)}", "Add tag"
    else:
        description, label = f"Set {title} to {preference}", f"Set to {preference}"
    return await propose_action(
        ctx, "mark_playing_song", tool_input, description, details, label=label
    )


async def exec_mark_playing_song(action: PendingAction, user_id: str) -> JsonValue:
    """Store the mark, dated now, on the song that was proposed."""
    details = action.details
    command = MarkPlayingSongCommand(
        user_id=user_id,
        service=require_str(details, "service"),
        song_id=require_str(details, "song_id"),
        marked_at=datetime.now(UTC),
        raw_tag=opt_str(details, "tag"),
        preference=opt_preference(details, "preference"),
    )
    result = await commit(
        lambda uow: MarkPlayingSongUseCase().execute(command, uow),
        user_id,
        not_found="The service doesn't know this song any more. Nothing was stored.",
        invalid_prefix="The mark failed validation at confirm time",
    )
    return confirmed(
        action,
        "tag" if command.raw_tag else "rate",
        track_id=str(result.playing.track.id),
        preference=result.playing.preference,
        tags=[user_text(tag) for tag in result.playing.tags],
    )


SPECS: list[dict[str, object]] = [
    {
        "name": "query_now_playing",
        "description": (
            "Call this when the user asks about the song that plays right now, or"
            " says 'this song'. It gives the song, podcast or advert on any of their"
            " devices, how far it is, and the library's own track with its tags and"
            " rating. 'library_track' is null when the library doesn't have the song."
            " Don't call it over and over to wait for the next song."
        ),
        "input_schema": QUERY_NOW_PLAYING_INPUT_SCHEMA,
        "dispatch": handle_query_now_playing,
        "use_cases": ("GetNowPlayingUseCase", "FindPlayingTrackUseCase"),
        "kind": "read",
    },
    {
        "name": "steer_playback",
        "description": (
            "Call this only when the user asks to pause, resume, skip, go back or"
            " seek. 'Skip this' while a song plays means the next song; the rating"
            " 'skip' is set with mark_playing_song, only if they ask for a rating. It acts on their device at once, without a confirmation. Send it"
            " once: 'no_answer' means that it may have worked, so read"
            " query_now_playing instead of sending it again. For any other outcome"
            " than 'done', tell the user what 'message' says."
        ),
        "input_schema": STEER_PLAYBACK_INPUT_SCHEMA,
        "dispatch": handle_steer_playback,
        "use_cases": ("SteerPlaybackUseCase",),
        "kind": "control",
    },
    {
        "name": "mark_playing_song",
        "description": (
            "Call this to propose a tag or a rating for the song that plays right"
            " now, also when the library doesn't have it yet: the song joins the"
            " library with the mark. Give either 'tag' or 'preference'. For a track"
            " that you know by its track_id, use manage_tags or set_preferences."
        ),
        "input_schema": MARK_PLAYING_SONG_INPUT_SCHEMA,
        "dispatch": handle_mark_playing_song,
        "use_cases": ("MarkPlayingSongUseCase",),
        "kind": "write",
        "executor": exec_mark_playing_song,
    },
]
