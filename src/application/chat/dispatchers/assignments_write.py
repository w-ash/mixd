"""Write tool: ``manage_playlist_assignments`` — two-phase-confirmed playlist rules.

A rule (``PlaylistAssignment``) gives a rating or a tag to each song that is added to a
service's playlist. Two operations: 'create' gives several playlists of one service
the same rule, 'delete' removes one. ``run_sync`` applies the rules of a service.
Propose/commit like every write tool — ``handle_manage_playlist_assignments``
validates and stores a pending action carrying the exact commit parameters;
``exec_manage_playlist_assignments`` reconstructs the use-case Command from
``action.details`` at confirm time and runs the same use case the web UI calls
(identical RLS scoping and value validation).
"""

from collections.abc import Mapping

from src.application.chat.dispatchers._common import (
    commit,
    confirmed,
    propose_action,
    require_choice,
    require_str,
    require_uuid,
    require_uuid_list,
    user_text,
)
from src.application.chat.dispatchers._targets import (
    assignment_text,
    connector_label,
    load_assignments,
    load_connector_playlist,
    name_lines,
    quoted,
)
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.use_cases._shared.sync_targets import sync_target_name
from src.application.use_cases.create_playlist_assignments import (
    CreatePlaylistAssignmentsCommand,
    CreatePlaylistAssignmentsUseCase,
)
from src.application.use_cases.delete_playlist_assignment import (
    DeletePlaylistAssignmentCommand,
    DeletePlaylistAssignmentUseCase,
)
from src.domain.entities.playlist_assignment import (
    AssignmentActionType,
    PlaylistRuleSummary,
)
from src.domain.entities.preference import PREFERENCE_STATES
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import ToolExecutionError

_OPERATIONS = ("create", "delete")
_ACTION_TYPES = ("set_preference", "add_tag")
_RATINGS = "/".join(PREFERENCE_STATES)

_ASSIGN_NOT_FOUND = (
    "A connector playlist could not be found — it may have been removed since "
    "this rule was proposed. Re-check and try again."
)
_ASSIGN_INVALID_PREFIX = "The rule failed validation at confirm time"


MANAGE_PLAYLIST_ASSIGNMENTS_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": list(_OPERATIONS),
            "description": (
                "'create': give the playlists a rule (need connector_playlist_ids + "
                "action_type + action_value). 'delete': remove a rule (need "
                "assignment_id)."
            ),
        },
        "connector_playlist_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "create: UUIDs of the cached connector playlists, all of one service."
            ),
        },
        "action_type": {
            "type": "string",
            "enum": list(_ACTION_TYPES),
            "description": (
                f"create: 'set_preference' (action_value is one of {_RATINGS}) or "
                "'add_tag' (action_value is a tag name). A playlist has one rating at "
                "most: a new one takes the place of the old."
            ),
        },
        "action_value": {
            "type": "string",
            "description": (
                "create: the rating or tag name that each song of the playlists gets."
            ),
        },
        "assignment_id": {
            "type": "string",
            "description": "delete: UUID of the rule to remove.",
        },
    },
    "required": ["operation"],
    "additionalProperties": False,
}


def _to_action_type(value: str) -> AssignmentActionType:
    """Coerce a tool ``action_type`` string to the domain literal (no cast)."""
    match value:
        case "set_preference":
            return "set_preference"
        case "add_tag":
            return "add_tag"
        case _:
            raise ToolExecutionError(
                f"action_type must be one of: set_preference, add_tag (got {value!r})"
            )


async def handle_manage_playlist_assignments(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose a change of the playlist rules — nothing persists until the user confirms.

    Validates the operation's required inputs (missing/mistyped fields raise
    ``ToolExecutionError`` naming what is wrong so the model self-corrects in the
    same turn) and stores the exact commit parameters in ``details``.
    """
    operation = require_choice(tool_input, "operation", _OPERATIONS)

    if operation == "create":
        playlist_ids = require_uuid_list(tool_input, "connector_playlist_ids")
        action_type = require_choice(tool_input, "action_type", _ACTION_TYPES)
        action_value = require_str(tool_input, "action_value")
        playlists = [
            await load_connector_playlist(ctx, playlist_id)
            for playlist_id in dict.fromkeys(playlist_ids)
        ]
        services = {connector for connector, _ in playlists}
        if len(services) != 1:
            raise ToolExecutionError(
                "connector_playlist_ids must all be on one service. Propose one rule "
                "for each service."
            )
        [service] = services
        names = [quoted(name) for _, name in playlists]
        where = names[0] if len(names) == 1 else f"{len(names)} playlists"
        description = f"Add a rule to {where} on {connector_label(service)}"
        label = "Add rule"
        details: JsonDict = {
            "operation": operation,
            "connector_playlist_ids": [str(i) for i in dict.fromkeys(playlist_ids)],
            "action_type": action_type,
            "action_value": action_value,
            "changes": [
                f"The rule {assignment_text(action_type, action_value)}",
                *(name_lines(names) if len(names) > 1 else ()),
                "It starts with the next sync of the playlist rules",
            ],
        }
    else:  # delete
        assignment_id = require_uuid(tool_input, "assignment_id")
        [(assignment, playlist)] = await load_assignments(ctx, [assignment_id])
        rule = assignment_text(assignment.action_type, assignment.action_value)
        description = f"Delete a rule of {quoted(playlist.display_name)}"
        label = "Delete rule"
        details = {
            "operation": operation,
            "assignment_id": str(assignment_id),
            "warning": "Tags and ratings that it gave stay in place.",
            "changes": [f"The rule {rule}"],
        }

    return await propose_action(
        ctx,
        "manage_playlist_assignments",
        tool_input,
        description,
        details,
        label=label,
    )


def _project_assignment(rule: PlaylistRuleSummary) -> JsonDict:
    """Compact model-facing view of a rule — ids raw, names and value marked."""
    return {
        "assignment_id": str(rule.id),
        "connector_playlist_id": str(rule.connector_playlist_id),
        "playlist_name": user_text(rule.playlist_name),
        "action_type": rule.action_type,
        "action_value": user_text(rule.action_value),
    }


async def exec_manage_playlist_assignments(
    action: PendingAction, user_id: str
) -> JsonValue:
    """Commit the proposed change via its use case.

    Reconstructs the Command from ``action.details`` and runs the same use case
    the web UI calls — the domain entity re-validates ``action_value`` at
    construction, so an invalid preference/tag surfaces as an actionable error.
    """
    details = action.details
    operation = str(details["operation"])

    if operation == "create":
        command = CreatePlaylistAssignmentsCommand(
            user_id=user_id,
            connector_playlist_ids=require_uuid_list(details, "connector_playlist_ids"),
            action_type=_to_action_type(str(details["action_type"])),
            raw_action_value=str(details["action_value"]),
        )
        result = await commit(
            lambda uow: CreatePlaylistAssignmentsUseCase().execute(command, uow),
            user_id,
            not_found=_ASSIGN_NOT_FOUND,
            invalid_prefix=_ASSIGN_INVALID_PREFIX,
        )
        return confirmed(
            action,
            operation,
            assignments=[_project_assignment(rule) for rule in result.assignments],
            created=result.created,
            # The songs that are there already get it with this ``run_sync``.
            sync_target=sync_target_name(result.service, "playlist_rules"),
        )

    if operation == "delete":
        delete_command = DeletePlaylistAssignmentCommand(
            user_id=user_id,
            assignment_id=require_uuid(details, "assignment_id"),
        )
        deleted = await commit(
            lambda uow: DeletePlaylistAssignmentUseCase().execute(delete_command, uow),
            user_id,
            not_found=(
                "The rule no longer exists — it may have already been "
                "deleted. Nothing to do."
            ),
            invalid_prefix="The rule could not be deleted",
        )
        return confirmed(
            action,
            operation,
            assignment_id=str(delete_command.assignment_id),
            deleted=deleted.deleted,
        )

    raise ToolExecutionError(
        f"Unknown manage_playlist_assignments operation {operation!r}"
    )


SPECS: list[dict[str, object]] = [
    {
        "name": "manage_playlist_assignments",
        "description": (
            "Call this to propose a playlist rule, or the removal of one. A rule "
            f"gives a rating ({_RATINGS}) or a tag to each song that is in a "
            "service's playlist now or is added later. One call can give several "
            "playlists of one service the same rule. After a create, propose "
            "run_sync with the returned sync_target to apply it to the songs that "
            "are there already. Look up real ids with query_playlists "
            "first (connector_playlist_db_id, or source='rules' for assignment_id); "
            "never guess them."
        ),
        "input_schema": MANAGE_PLAYLIST_ASSIGNMENTS_INPUT_SCHEMA,
        "dispatch": handle_manage_playlist_assignments,
        "use_cases": (
            "CreatePlaylistAssignmentsUseCase",
            "DeletePlaylistAssignmentUseCase",
        ),
        "kind": "write",
        "executor": exec_manage_playlist_assignments,
    },
]
