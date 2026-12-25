"""Write tool: ``set_preferences`` — two-phase-confirmed preference mutations.

Propose/commit pattern (mirrors ``save_workflow``): ``handle_set_preferences``
validates the operation's inputs and stores a pending action carrying the exact
commit parameters plus a human-readable ``changes`` list; nothing mutates until
the user confirms. ``exec_set_preferences`` reconstructs the use-case Command
from ``action.details`` at confirm time — stamping ``source`` and ``preferred_at``
there, so the preference record captures the confirmation moment — and runs the
same use case the web UI calls (identical RLS scoping and validation).

Two operations: ``set`` writes (or, with a null state, clears) one track's
preference; ``sync_from_likes`` derives preferences from imported likes.
"""

from collections.abc import Mapping
from datetime import UTC, datetime

from src.application.chat.dispatchers._common import (
    commit,
    confirmed,
    propose_action,
    require_choice,
    require_uuid,
)
from src.application.chat.dispatchers._targets import (
    load_track,
    quoted,
    track_label,
)
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases.set_track_preferences import (
    PreferenceChange,
    SetTrackPreferencesCommand,
    SetTrackPreferencesUseCase,
)
from src.application.use_cases.sync_preferences_from_likes import (
    SyncPreferencesFromLikesCommand,
    SyncPreferencesFromLikesUseCase,
)
from src.domain.entities.preference import PreferenceState
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.entities.sourced_metadata import MetadataSource
from src.domain.exceptions import ToolExecutionError

# Agent-initiated preference writes are manual edits — same source the UI uses.
_AGENT_SOURCE: MetadataSource = "manual"

_OPERATIONS = ("set", "sync_from_likes")
_STATES = ("hmm", "nah", "yah", "star")

# Shared commit-time failure messages for this module's preference use cases.
_COMMIT_NOT_FOUND = (
    "The change could not be applied — the track no longer exists. It may have "
    "been removed since the change was proposed."
)
_COMMIT_INVALID_PREFIX = "The preference change failed validation at confirm time"


_WORTH = "A like becomes " + " and ".join(
    f"{service.likes.worth} on {service.display_name}"
    for service in default_connector_catalog().list_descriptors()
    if service.likes is not None and service.likes.worth is not None
)


SET_PREFERENCES_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": list(_OPERATIONS),
            "description": (
                "The preference change to perform. 'set': write one track's "
                "preference (need track_id; pass state, or omit/null to clear "
                "it). 'sync_from_likes': derive preferences from already-imported "
                f"likes, skipping tracks whose manual preference should win. {_WORTH}."
            ),
        },
        "track_id": {
            "type": "string",
            "description": "set: UUID of the track (from a library query).",
        },
        "state": {
            "type": "string",
            "enum": list(_STATES),
            "description": (
                "set: the preference to record — hmm (undecided), nah "
                "(rejected), yah (approved), or star (highly curated). Omit or "
                "pass null to clear an existing preference."
            ),
        },
    },
    "required": ["operation"],
    "additionalProperties": False,
}


def _coerce_state(value: object) -> PreferenceState:
    """Narrow a raw value to a ``PreferenceState`` literal without ``cast``."""
    match value:
        case "hmm":
            return "hmm"
        case "nah":
            return "nah"
        case "yah":
            return "yah"
        case "star":
            return "star"
        case _:
            raise ToolExecutionError(
                "'state' must be one of hmm, nah, yah, star (or omit to clear), "
                f"got {value!r}"
            )


async def handle_set_preferences(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose a preference change — nothing persists until the user confirms.

    Validates required inputs (missing/mistyped fields raise
    ``ToolExecutionError`` naming what is wrong so the model self-corrects in the
    same turn) and stores the exact commit parameters in ``details``.
    """
    operation = require_choice(tool_input, "operation", _OPERATIONS)

    if operation == "set":
        track_id = require_uuid(tool_input, "track_id")
        raw_state = tool_input.get("state")
        state: PreferenceState | None = (
            None if raw_state is None else _coerce_state(raw_state)
        )
        track = await load_track(ctx, track_id)
        if state is None:
            description = f"Clear the preference on {quoted(track.title)}"
            label = "Clear preference"
        else:
            description = f"Set {quoted(track.title)} to {state}"
            label = f"Set to {state}"
        details: JsonDict = {
            "operation": operation,
            "track_id": str(track_id),
            "state": state,
            "changes": [f"The track is {track_label(track)}"],
        }
    else:  # sync_from_likes
        description = "Set preferences from your likes"
        label = "Set preferences"
        details = {
            "operation": operation,
            "changes": [
                _WORTH,
                "Preferences you set yourself stay as they are",
            ],
        }

    return await propose_action(
        ctx, "set_preferences", tool_input, description, details, label=label
    )


async def exec_set_preferences(action: PendingAction, user_id: str) -> JsonValue:
    """Commit the proposed preference change via its use case.

    Reconstructs the Command from ``action.details`` and stamps ``source`` +
    ``preferred_at`` now (confirm time), so the preference records the moment the
    user approved rather than when the model proposed.
    """
    details = action.details
    operation = str(details["operation"])

    if operation == "set":
        raw_state = details.get("state")
        state: PreferenceState | None = (
            None if raw_state is None else _coerce_state(raw_state)
        )
        change = PreferenceChange(
            track_id=require_uuid(details, "track_id"), state=state
        )
        command = SetTrackPreferencesCommand(
            user_id=user_id,
            changes=[change],
            source=_AGENT_SOURCE,
            preferred_at=datetime.now(UTC),
        )
        result = await commit(
            lambda uow: SetTrackPreferencesUseCase().execute(command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        [outcome] = result.outcomes
        return confirmed(
            action,
            operation,
            track_id=str(outcome.track_id),
            state=outcome.state,
            changed=outcome.changed,
        )

    if operation == "sync_from_likes":
        sync_command = SyncPreferencesFromLikesCommand(user_id=user_id)
        synced = await commit(
            lambda uow: SyncPreferencesFromLikesUseCase().execute(sync_command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        return confirmed(
            action,
            operation,
            created=synced.created,
            upgraded=synced.upgraded,
            skipped=synced.skipped,
        )

    raise ToolExecutionError(f"Unknown set_preferences operation {operation!r}")


SPECS: list[dict[str, object]] = [
    {
        "name": "set_preferences",
        "description": (
            "Call this to propose a preference change on the user's library — "
            "recording (or clearing) one track's hmm/nah/yah/star verdict, or "
            "deriving preferences in bulk from already-imported likes. Look up the real track_id (query_library) "
            "before setting one; never guess it."
        ),
        "input_schema": SET_PREFERENCES_INPUT_SCHEMA,
        "dispatch": handle_set_preferences,
        "use_cases": (
            "SetTrackPreferencesUseCase",
            "SyncPreferencesFromLikesUseCase",
        ),
        "kind": "write",
        "executor": exec_set_preferences,
    },
]
