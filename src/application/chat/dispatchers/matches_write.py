"""``manage_track_matches`` — two-phase writes over connector-mapping matches.

One tool, five operations selected by an ``operation`` discriminator:
``relink`` (move a mapping to a different canonical track), ``unlink`` (sever a
mapping, destructive), ``set_primary`` (promote a mapping to primary for its
connector), ``resolve_review`` (accept/reject a queued match review), and
``unreject`` (withdraw a remembered cannot-link rejection so a pair can be
proposed again).

``handle_manage_track_matches`` *proposes*: it coerces the per-operation fields,
builds a human-readable confirmation card (with a destructive ``warning`` for
``unlink``), and stores a pending action — nothing mutates yet. After the user
confirms, the registry routes the claimed action to
``exec_manage_track_matches``, which reconstructs the Command from ``details``
and runs the matching use case through ``execute_use_case`` exactly as the web
UI does, so RLS scoping and validation are identical to a human doing it.
"""

from collections.abc import Mapping
from typing import Literal, cast

from src.application.chat.dispatchers._common import (
    commit,
    confirmed,
    propose_action,
    require_choice,
    require_uuid,
)
from src.application.chat.dispatchers._targets import (
    connector_label,
    load_mapping,
    load_rejection,
    load_review,
    load_track,
    load_tracks,
    quoted,
    track_label,
)
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.use_cases.relink_connector_track import (
    RelinkConnectorTrackCommand,
    RelinkConnectorTrackUseCase,
)
from src.application.use_cases.resolve_match_review import (
    ResolveMatchReviewCommand,
    ResolveMatchReviewUseCase,
)
from src.application.use_cases.set_primary_mapping import (
    SetPrimaryMappingCommand,
    SetPrimaryMappingUseCase,
)
from src.application.use_cases.unlink_connector_track import (
    UnlinkConnectorTrackCommand,
    UnlinkConnectorTrackUseCase,
)
from src.application.use_cases.unreject_mapping_candidate import (
    UnrejectMappingCandidateCommand,
    UnrejectMappingCandidateUseCase,
)
from src.domain.entities.shared import JsonDict, JsonValue

_OPERATIONS = ("relink", "unlink", "set_primary", "resolve_review", "unreject")
_REVIEW_ACTIONS = ("accept", "reject")

# Shared commit-time failure messages for this module's match use cases.
_COMMIT_NOT_FOUND = (
    "The mapping, track, review, or rejection no longer exists — it may have "
    "changed since this action was proposed. Re-check the match and try again."
)
_COMMIT_INVALID_PREFIX = "The match operation is no longer valid"

MANAGE_TRACK_MATCHES_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": list(_OPERATIONS),
            "description": (
                "Which match operation to perform. 'relink' moves a mapping to "
                "another track (needs mapping_id, new_track_id, current_track_id). "
                "'unlink' severs a mapping (destructive; needs mapping_id, "
                "current_track_id). 'set_primary' promotes a mapping to primary "
                "for its connector (needs mapping_id, track_id). 'resolve_review' "
                "accepts or rejects a queued match review (needs review_id, action). "
                "'unreject' withdraws a remembered cannot-link rejection so the pair "
                "can be proposed again (needs connector_track_id, candidate_track_id)."
            ),
        },
        "mapping_id": {
            "type": "string",
            "description": (
                "UUID of the connector mapping. Required for relink, unlink, "
                "set_primary."
            ),
        },
        "current_track_id": {
            "type": "string",
            "description": (
                "UUID of the track the mapping is currently attached to (tamper "
                "guard). Required for relink and unlink."
            ),
        },
        "new_track_id": {
            "type": "string",
            "description": "UUID of the target track to relink onto. Required for relink.",
        },
        "track_id": {
            "type": "string",
            "description": "UUID of the track the mapping is on. Required for set_primary.",
        },
        "review_id": {
            "type": "string",
            "description": "UUID of the match review to resolve. Required for resolve_review.",
        },
        "action": {
            "type": "string",
            "enum": list(_REVIEW_ACTIONS),
            "description": (
                "resolve_review: 'accept' creates the real mapping, 'reject' "
                "marks it rejected so it is not re-queued."
            ),
        },
        "connector_track_id": {
            "type": "string",
            "description": (
                "UUID of the connector track whose rejection to withdraw. "
                "Required for unreject."
            ),
        },
        "candidate_track_id": {
            "type": "string",
            "description": (
                "UUID of the previously-rejected candidate track. Required for "
                "unreject."
            ),
        },
    },
    "required": ["operation"],
    "additionalProperties": False,
}


async def _propose_relink(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    mapping_id = require_uuid(tool_input, "mapping_id")
    new_track_id = require_uuid(tool_input, "new_track_id")
    current_track_id = require_uuid(tool_input, "current_track_id")
    source = await load_mapping(ctx, mapping_id, current_track_id)
    current, new = await load_tracks(ctx, [current_track_id, new_track_id])
    service = connector_label(source.connector_name)
    details: JsonDict = {
        "operation": "relink",
        "mapping_id": str(mapping_id),
        "new_track_id": str(new_track_id),
        "current_track_id": str(current_track_id),
        "changes": [
            f"It is {track_label(source)} on {service}",
            f"Now matched to {track_label(current)}",
            f"Then matched to {track_label(new)}",
        ],
    }
    return await propose_action(
        ctx,
        "manage_track_matches",
        tool_input,
        f"Move a {service} match to {quoted(new.title)}",
        details,
        label="Move match",
    )


async def _propose_unlink(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    mapping_id = require_uuid(tool_input, "mapping_id")
    current_track_id = require_uuid(tool_input, "current_track_id")
    source = await load_mapping(ctx, mapping_id, current_track_id)
    track = await load_track(ctx, current_track_id)
    service = connector_label(source.connector_name)
    details: JsonDict = {
        "operation": "unlink",
        "mapping_id": str(mapping_id),
        "current_track_id": str(current_track_id),
        "changes": [
            f"It is {track_label(source)} on {service}",
            f"It no longer counts as {track_label(track)}",
            "If nothing else matches it, it becomes a track of its own",
        ],
        "severity": "destructive",
        "warning": "The two tracks stop sharing plays and likes.",
    }
    return await propose_action(
        ctx,
        "manage_track_matches",
        tool_input,
        f"Remove the {service} match from {quoted(track.title)}",
        details,
        label="Remove match",
    )


async def _propose_set_primary(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    mapping_id = require_uuid(tool_input, "mapping_id")
    track_id = require_uuid(tool_input, "track_id")
    source = await load_mapping(ctx, mapping_id, track_id)
    track = await load_track(ctx, track_id)
    service = connector_label(source.connector_name)
    details: JsonDict = {
        "operation": "set_primary",
        "mapping_id": str(mapping_id),
        "track_id": str(track_id),
        "changes": [f"{track_label(source)} becomes the one Mixd uses on {service}"],
    }
    return await propose_action(
        ctx,
        "manage_track_matches",
        tool_input,
        f"Set the main {service} match of {quoted(track.title)}",
        details,
        label="Set main match",
    )


async def _propose_resolve_review(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    review_id = require_uuid(tool_input, "review_id")
    review_action = require_choice(tool_input, "action", _REVIEW_ACTIONS)
    source, track = await load_review(ctx, review_id)
    verb, outcome = (
        ("Accept", "They count as the same track from now on")
        if review_action == "accept"
        else ("Reject", "Mixd won't suggest this pair again")
    )
    details: JsonDict = {
        "operation": "resolve_review",
        "review_id": str(review_id),
        "action": review_action,
        "changes": [f"{source}, matched to {track}", outcome],
    }
    return await propose_action(
        ctx,
        "manage_track_matches",
        tool_input,
        f"{verb} a suggested match",
        details,
        label=f"{verb} match",
    )


async def _propose_unreject(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    connector_track_id = require_uuid(tool_input, "connector_track_id")
    candidate_track_id = require_uuid(tool_input, "candidate_track_id")
    source, track = await load_rejection(ctx, connector_track_id, candidate_track_id)
    service = connector_label(source.connector_name)
    details: JsonDict = {
        "operation": "unreject",
        "connector_track_id": str(connector_track_id),
        "candidate_track_id": str(candidate_track_id),
        "changes": [
            f"{track_label(source)} on {service}, with {track_label(track)}",
            "Mixd can suggest this pair again",
        ],
    }
    return await propose_action(
        ctx,
        "manage_track_matches",
        tool_input,
        "Allow a match you rejected",
        details,
        label="Allow match",
    )


async def handle_manage_track_matches(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose one match operation — nothing mutates until the user confirms.

    Coerces the per-operation fields up front so an unparseable id can never sit
    in a pending action, then stores a confirmation card. Missing/invalid fields
    raise ``ToolExecutionError`` naming what is required so the model
    self-corrects in the same turn.
    """
    operation = require_choice(tool_input, "operation", _OPERATIONS)
    if operation == "relink":
        return await _propose_relink(tool_input, ctx)
    if operation == "unlink":
        return await _propose_unlink(tool_input, ctx)
    if operation == "set_primary":
        return await _propose_set_primary(tool_input, ctx)
    if operation == "unreject":
        return await _propose_unreject(tool_input, ctx)
    return await _propose_resolve_review(tool_input, ctx)


async def _exec_relink(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = RelinkConnectorTrackCommand(
        user_id=user_id,
        mapping_id=require_uuid(d, "mapping_id"),
        new_track_id=require_uuid(d, "new_track_id"),
        current_track_id=require_uuid(d, "current_track_id"),
    )
    result = await commit(
        lambda uow: RelinkConnectorTrackUseCase().execute(command, uow),
        user_id,
        not_found=_COMMIT_NOT_FOUND,
        invalid_prefix=_COMMIT_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "relink",
        old_track_id=str(result.old_track_id),
        new_track_id=str(result.new_track_id),
    )


async def _exec_unlink(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = UnlinkConnectorTrackCommand(
        user_id=user_id,
        mapping_id=require_uuid(d, "mapping_id"),
        current_track_id=require_uuid(d, "current_track_id"),
    )
    result = await commit(
        lambda uow: UnlinkConnectorTrackUseCase().execute(command, uow),
        user_id,
        not_found=_COMMIT_NOT_FOUND,
        invalid_prefix=_COMMIT_INVALID_PREFIX,
    )
    orphan = result.orphan_track_id
    return confirmed(
        action,
        "unlink",
        deleted_mapping_id=str(result.deleted_mapping_id),
        orphan_track_id=str(orphan) if orphan is not None else None,
    )


async def _exec_set_primary(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = SetPrimaryMappingCommand(
        user_id=user_id,
        mapping_id=require_uuid(d, "mapping_id"),
        track_id=require_uuid(d, "track_id"),
    )
    # SetPrimaryMappingUseCase.execute returns None — the confirmation echoes
    # the committed ids rather than a Result object.
    await commit(
        lambda uow: SetPrimaryMappingUseCase().execute(command, uow),
        user_id,
        not_found=_COMMIT_NOT_FOUND,
        invalid_prefix=_COMMIT_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "set_primary",
        mapping_id=str(command.mapping_id),
        track_id=str(command.track_id),
    )


async def _exec_resolve_review(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = ResolveMatchReviewCommand(
        user_id=user_id,
        review_id=require_uuid(d, "review_id"),
        action=cast("Literal['accept', 'reject']", str(d["action"])),
    )
    result = await commit(
        lambda uow: ResolveMatchReviewUseCase().execute(command, uow),
        user_id,
        not_found=_COMMIT_NOT_FOUND,
        invalid_prefix=_COMMIT_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "resolve_review",
        review_id=str(result.review.id),
        review_status=result.review.status,
        mapping_created=result.mapping_created,
    )


async def _exec_unreject(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = UnrejectMappingCandidateCommand(
        user_id=user_id,
        connector_track_id=require_uuid(d, "connector_track_id"),
        candidate_track_id=require_uuid(d, "candidate_track_id"),
        source="assistant",
    )
    result = await commit(
        lambda uow: UnrejectMappingCandidateUseCase().execute(command, uow),
        user_id,
        not_found=_COMMIT_NOT_FOUND,
        invalid_prefix=_COMMIT_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "unreject",
        connector_name=result.connector_name,
        connector_track_id=str(result.connector_track_id),
        candidate_track_id=str(result.candidate_track_id),
    )


async def exec_manage_track_matches(action: PendingAction, user_id: str) -> JsonValue:
    """Commit the proposed match operation through its use case.

    Re-validates at commit time: a mapping/track/review/rejection that changed
    or vanished between propose and confirm surfaces as an actionable
    ``ToolExecutionError`` (``NotFoundError`` → gone; ``ValueError`` → the
    guard/state check the use case runs) instead of a raw failure.
    """
    d = action.details
    operation = str(d["operation"])
    if operation == "relink":
        return await _exec_relink(action, user_id)
    if operation == "unlink":
        return await _exec_unlink(action, user_id)
    if operation == "set_primary":
        return await _exec_set_primary(action, user_id)
    if operation == "unreject":
        return await _exec_unreject(action, user_id)
    return await _exec_resolve_review(action, user_id)


SPECS: list[dict[str, object]] = [
    {
        "name": "manage_track_matches",
        "description": (
            "Call this to propose a change to how a connector track is matched "
            "to a canonical track — relinking a mapping to another track, "
            "severing it, promoting it to primary for its connector, "
            "resolving a queued match review, or withdrawing a remembered "
            "cannot-link rejection so a pair can be proposed again. Unlink is "
            "destructive. Look up real mapping_ids, review_ids, and rejected "
            "pairs first; never guess them."
        ),
        "input_schema": MANAGE_TRACK_MATCHES_INPUT_SCHEMA,
        "dispatch": handle_manage_track_matches,
        "use_cases": (
            "RelinkConnectorTrackUseCase",
            "UnlinkConnectorTrackUseCase",
            "SetPrimaryMappingUseCase",
            "ResolveMatchReviewUseCase",
            "UnrejectMappingCandidateUseCase",
        ),
        "kind": "write",
        "executor": exec_manage_track_matches,
    },
]
