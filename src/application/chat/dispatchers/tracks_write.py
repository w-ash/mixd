"""``merge_tracks`` — the two-phase write tool that folds one track into another.

Destructive and single-action (no operation discriminator). ``handle_merge_tracks``
*proposes*: it validates the two ids, builds a human-readable confirmation card
carrying a destructive ``warning``, and stores a pending action — nothing merges
yet. After the user confirms, the registry routes the claimed action to
``exec_merge_tracks``, which reconstructs the Command from ``details`` and runs
the merge through ``execute_use_case`` exactly as the web UI does, so RLS scoping
and validation are identical to a human doing it.
"""

from collections.abc import Mapping

from src.application.chat.dispatchers._common import (
    commit,
    confirmed,
    project_track,
    propose_action,
    require_uuid,
)
from src.application.chat.dispatchers._targets import (
    load_tracks,
    quoted,
    track_label,
)
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.use_cases.merge_tracks import (
    MergeTrackAndFetchDetailsUseCase,
    MergeTracksCommand,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import ToolExecutionError

MERGE_TRACKS_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "winner_id": {
            "type": "string",
            "description": (
                "UUID of the canonical track to keep. All references (plays, "
                "likes, playlist entries, mappings) from the loser move onto it."
            ),
        },
        "loser_id": {
            "type": "string",
            "description": (
                "UUID of the duplicate track to fold into the winner. It and its "
                "identity cease to exist independently after the merge."
            ),
        },
    },
    "required": ["winner_id", "loser_id"],
    "additionalProperties": False,
}


async def handle_merge_tracks(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose merging the loser track into the winner — nothing merges yet.

    Validates both ids up front so an unparseable id can never sit in a pending
    action, then stores a destructive confirmation card. The mutation runs only
    through ``exec_merge_tracks`` after the user confirms.
    """
    winner_id = require_uuid(tool_input, "winner_id")
    loser_id = require_uuid(tool_input, "loser_id")
    if winner_id == loser_id:
        raise ToolExecutionError(
            "winner_id and loser_id must be different tracks — a track cannot be "
            "merged into itself."
        )

    winner, loser = await load_tracks(ctx, [winner_id, loser_id])
    details: JsonDict = {
        "operation": "merge",
        "winner_id": str(winner_id),
        "loser_id": str(loser_id),
        "changes": [
            f"{track_label(winner)} is kept",
            (
                "It takes over the plays, likes, playlist places and service "
                "matches of the other"
            ),
            f"{track_label(loser)} is removed",
        ],
        "severity": "destructive",
        "warning": "You can't undo a merge.",
    }
    return await propose_action(
        ctx,
        "merge_tracks",
        tool_input,
        f"Merge {quoted(loser.title)} into {quoted(winner.title)}",
        details,
        label="Merge tracks",
    )


async def exec_merge_tracks(action: PendingAction, user_id: str) -> JsonValue:
    """Commit the proposed merge, returning the winner's refreshed detail view.

    Routes through ``MergeTrackAndFetchDetailsUseCase`` so the confirmed result
    carries the merged winner. A track deleted between propose and confirm, or a
    now-invalid pair, surfaces as an actionable error instead of a raw failure.
    """
    d = action.details
    command = MergeTracksCommand(
        user_id=user_id,
        winner_id=require_uuid(d, "winner_id"),
        loser_id=require_uuid(d, "loser_id"),
    )
    result = await commit(
        lambda uow: MergeTrackAndFetchDetailsUseCase().execute(command, uow),
        user_id,
        not_found=(
            "One of the tracks no longer exists — it may have been merged or "
            "deleted since this merge was proposed. Re-check the tracks and try "
            "again."
        ),
        invalid_prefix="The merge is no longer valid",
    )

    return confirmed(action, "merge", merged_track=project_track(result.track))


SPECS: list[dict[str, object]] = [
    {
        "name": "merge_tracks",
        "description": (
            "Call this to propose merging two duplicate canonical tracks into one. Pass "
            "winner_id (the track to keep) and loser_id (the duplicate to fold "
            "in) — both required UUIDs. All plays, likes, playlist entries, and "
            "connector mappings move onto the winner and the loser is "
            "soft-deleted. This is destructive and irreversible."
        ),
        "input_schema": MERGE_TRACKS_INPUT_SCHEMA,
        "dispatch": handle_merge_tracks,
        "use_cases": ("MergeTracksUseCase", "MergeTrackAndFetchDetailsUseCase"),
        "kind": "write",
        "executor": exec_merge_tracks,
    },
]
