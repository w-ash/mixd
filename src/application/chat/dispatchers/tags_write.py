"""Write tool: ``manage_tags`` — two-phase-confirmed tag mutations.

Propose/commit pattern (mirrors ``save_workflow``): ``handle_manage_tags``
validates the operation's inputs and stores a pending action carrying the exact
commit parameters plus a human-readable ``changes`` list; nothing mutates until
the user confirms. ``exec_manage_tags`` reconstructs the use-case Command from
``action.details`` at confirm time — stamping ``source`` and ``tagged_at`` there,
so the tag record captures the confirmation moment — and runs the same use case
the web UI calls (identical RLS scoping and validation). The destructive
operations (delete, merge) carry a ``severity`` + ``warning`` the confirmation
card surfaces.

Tag names are committed verbatim from their own ``details`` fields. In the text
of the card they are quoted as user data, like every other name.
"""

from collections.abc import Mapping
from datetime import UTC, datetime

from src.application.chat.dispatchers._common import (
    commit,
    confirmed,
    plural,
    propose_action,
    require_choice,
    require_str,
    require_uuid,
    require_uuid_list,
    user_text,
)
from src.application.chat.dispatchers._targets import (
    count_tagged,
    load_track,
    load_tracks,
    name_lines,
    quoted,
    track_label,
)
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.use_cases.batch_tag_tracks import (
    BatchTagTracksCommand,
    BatchTagTracksUseCase,
)
from src.application.use_cases.tag_track import TagTrackCommand, TagTrackUseCase
from src.application.use_cases.tag_vocabulary import (
    DeleteTagCommand,
    DeleteTagUseCase,
    MergeTagsCommand,
    MergeTagsUseCase,
    RenameTagCommand,
    RenameTagUseCase,
)
from src.application.use_cases.untag_track import (
    UntagTrackCommand,
    UntagTrackUseCase,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.entities.sourced_metadata import MetadataSource
from src.domain.exceptions import ToolExecutionError

# Agent-initiated tag writes are manual edits — same source the CLI/web use.
_AGENT_SOURCE: MetadataSource = "manual"

_OPERATIONS = ("tag", "untag", "batch_tag", "rename", "merge", "delete")

# Shared commit-time failure messages for this module's tag use cases.
_COMMIT_NOT_FOUND = (
    "The change could not be applied — a track referenced by this tag operation "
    "no longer exists. Re-check the tracks and try again."
)
_COMMIT_INVALID_PREFIX = "The tag operation failed validation at confirm time"


MANAGE_TAGS_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": list(_OPERATIONS),
            "description": (
                "The tag mutation to perform. 'tag'/'untag': add or remove one "
                "tag on one track (need track_id + tag). 'batch_tag': add one "
                "tag to many tracks (need track_ids + tag). 'rename': rename a "
                "tag across all tracks (need source_tag + target_tag). 'merge': "
                "collapse source_tag into target_tag across all tracks "
                "(destructive; need source_tag + target_tag). 'delete': remove a "
                "tag from all tracks (destructive; need tag)."
            ),
        },
        "track_id": {
            "type": "string",
            "description": "tag/untag: UUID of the track (from a library query).",
        },
        "track_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": "batch_tag: UUIDs of the tracks to tag.",
        },
        "tag": {
            "type": "string",
            "description": "tag/untag/delete: the tag name.",
        },
        "source_tag": {
            "type": "string",
            "description": "rename/merge: the existing tag to rename or merge from.",
        },
        "target_tag": {
            "type": "string",
            "description": "rename/merge: the new or destination tag name.",
        },
    },
    "required": ["operation"],
    "additionalProperties": False,
}


async def handle_manage_tags(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose a tag mutation — nothing persists until the user confirms.

    Validates the operation's required inputs (missing/mistyped fields raise
    ``ToolExecutionError`` naming what is wrong so the model self-corrects in the
    same turn) and stores the exact commit parameters in ``details``. The two
    destructive operations add a ``severity``/``warning`` pair.
    """
    operation = require_choice(tool_input, "operation", _OPERATIONS)

    if operation == "tag":
        track_id = require_uuid(tool_input, "track_id")
        tag = require_str(tool_input, "tag")
        track = await load_track(ctx, track_id)
        description = f"Tag {quoted(track.title)} with {quoted(tag)}"
        label = "Add tag"
        details: JsonDict = {
            "operation": operation,
            "track_id": str(track_id),
            "tag": tag,
            "changes": [f"The track is {track_label(track)}"],
        }
    elif operation == "untag":
        track_id = require_uuid(tool_input, "track_id")
        tag = require_str(tool_input, "tag")
        track = await load_track(ctx, track_id)
        description = f"Remove the tag {quoted(tag)} from {quoted(track.title)}"
        label = "Remove tag"
        details = {
            "operation": operation,
            "track_id": str(track_id),
            "tag": tag,
            "changes": [f"The track is {track_label(track)}"],
        }
    elif operation == "batch_tag":
        track_ids = require_uuid_list(tool_input, "track_ids")
        tag = require_str(tool_input, "tag")
        tracks = await load_tracks(ctx, track_ids)
        count = len(track_ids)
        description = f"Tag {count} track{plural(count)} with {quoted(tag)}"
        label = f"Tag track{plural(count)}"
        details = {
            "operation": operation,
            "track_ids": [str(tid) for tid in track_ids],
            "tag": tag,
            "changes": name_lines([track_label(track) for track in tracks]),
        }
    elif operation == "rename":
        source_tag = require_str(tool_input, "source_tag")
        target_tag = require_str(tool_input, "target_tag")
        affected = await count_tagged(ctx, source_tag)
        description = f"Rename the tag {quoted(source_tag)} to {quoted(target_tag)}"
        label = "Rename tag"
        details = {
            "operation": operation,
            "source_tag": source_tag,
            "target_tag": target_tag,
            "changes": [f"It is on {affected}"],
        }
    elif operation == "merge":
        source_tag = require_str(tool_input, "source_tag")
        target_tag = require_str(tool_input, "target_tag")
        affected = await count_tagged(ctx, source_tag)
        description = f"Merge the tag {quoted(source_tag)} into {quoted(target_tag)}"
        label = "Merge tags"
        details = {
            "operation": operation,
            "source_tag": source_tag,
            "target_tag": target_tag,
            "severity": "destructive",
            "warning": f"The tag {quoted(source_tag)} is gone after this.",
            "changes": [f"{affected} change to {quoted(target_tag)}"],
        }
    else:  # delete
        tag = require_str(tool_input, "tag")
        affected = await count_tagged(ctx, tag)
        description = f"Delete the tag {quoted(tag)}"
        label = "Delete tag"
        details = {
            "operation": operation,
            "tag": tag,
            "severity": "destructive",
            "warning": "You can't undo this.",
            "changes": [f"It comes off {affected}"],
        }

    return await propose_action(
        ctx, "manage_tags", tool_input, description, details, label=label
    )


async def exec_manage_tags(action: PendingAction, user_id: str) -> JsonValue:
    """Commit the proposed tag mutation via its use case.

    Reconstructs the Command from ``action.details`` and stamps ``source`` +
    ``tagged_at`` now (confirm time), so the tag/event records the moment the
    user approved rather than when the model proposed.
    """
    details = action.details
    operation = str(details["operation"])
    tagged_at = datetime.now(UTC)

    if operation == "tag":
        command = TagTrackCommand(
            user_id=user_id,
            track_id=require_uuid(details, "track_id"),
            raw_tag=str(details["tag"]),
            source=_AGENT_SOURCE,
            tagged_at=tagged_at,
        )
        tagged = await commit(
            lambda uow: TagTrackUseCase().execute(command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        return confirmed(
            action, operation, tag=user_text(tagged.tag), changed=tagged.changed
        )

    if operation == "untag":
        untag_command = UntagTrackCommand(
            user_id=user_id,
            track_id=require_uuid(details, "track_id"),
            raw_tag=str(details["tag"]),
            source=_AGENT_SOURCE,
            tagged_at=tagged_at,
        )
        untagged = await commit(
            lambda uow: UntagTrackUseCase().execute(untag_command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        return confirmed(
            action, operation, tag=user_text(untagged.tag), changed=untagged.changed
        )

    if operation == "batch_tag":
        batch_command = BatchTagTracksCommand(
            user_id=user_id,
            track_ids=require_uuid_list(details, "track_ids"),
            raw_tag=str(details["tag"]),
            source=_AGENT_SOURCE,
            tagged_at=tagged_at,
        )
        batched = await commit(
            lambda uow: BatchTagTracksUseCase().execute(batch_command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        return confirmed(
            action,
            operation,
            tag=user_text(batched.tag),
            requested=batched.requested,
            tagged=batched.tagged,
        )

    if operation == "rename":
        rename_command = RenameTagCommand(
            user_id=user_id,
            source=str(details["source_tag"]),
            target=str(details["target_tag"]),
        )
        renamed = await commit(
            lambda uow: RenameTagUseCase().execute(rename_command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        return confirmed(
            action,
            operation,
            source_tag=user_text(str(details["source_tag"])),
            target_tag=user_text(str(details["target_tag"])),
            affected_count=renamed.affected_count,
        )

    if operation == "merge":
        merge_command = MergeTagsCommand(
            user_id=user_id,
            source=str(details["source_tag"]),
            target=str(details["target_tag"]),
        )
        merged = await commit(
            lambda uow: MergeTagsUseCase().execute(merge_command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        return confirmed(
            action,
            operation,
            source_tag=user_text(str(details["source_tag"])),
            target_tag=user_text(str(details["target_tag"])),
            affected_count=merged.affected_count,
        )

    if operation == "delete":
        delete_command = DeleteTagCommand(user_id=user_id, tag=str(details["tag"]))
        deleted = await commit(
            lambda uow: DeleteTagUseCase().execute(delete_command, uow),
            user_id,
            not_found=_COMMIT_NOT_FOUND,
            invalid_prefix=_COMMIT_INVALID_PREFIX,
        )
        return confirmed(
            action,
            operation,
            tag=user_text(str(details["tag"])),
            affected_count=deleted.affected_count,
        )

    raise ToolExecutionError(f"Unknown manage_tags operation {operation!r}")


SPECS: list[dict[str, object]] = [
    {
        "name": "manage_tags",
        "description": (
            "Call this to propose a tag change on the user's library — tagging "
            "or untagging one track, batch-tagging many, or renaming, merging, "
            "or deleting a tag everywhere. Merge and delete are destructive. "
            "Look up real track_ids (query_library) and tag names (list_tags) "
            "first; never guess them."
        ),
        "input_schema": MANAGE_TAGS_INPUT_SCHEMA,
        "dispatch": handle_manage_tags,
        "use_cases": (
            "TagTrackUseCase",
            "UntagTrackUseCase",
            "BatchTagTracksUseCase",
            "RenameTagUseCase",
            "MergeTagsUseCase",
            "DeleteTagUseCase",
        ),
        "kind": "write",
        "executor": exec_manage_tags,
    },
]
