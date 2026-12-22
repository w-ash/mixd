"""Two-phase write tools for canonical playlists and their entries.

Two tools, each selected by an ``operation`` discriminator:

- ``manage_playlist`` — ``create`` a new empty playlist, ``update`` (rename /
  redescribe) an existing one, or ``delete`` one (destructive).
- ``manage_playlist_entries`` — ``add`` tracks, ``remove`` entries, ``reorder``
  the whole entry list, or ``repair`` unresolved entries.

Each ``handle_*`` dispatcher *proposes*: it coerces the per-operation fields,
builds a human-readable confirmation card (with a destructive ``warning`` for
``delete``), and stores a pending action — nothing mutates yet. After the user
confirms, the registry routes the claimed action to the matching ``exec_*``,
which reconstructs the Command from ``action.details`` and runs the same use
case the web UI calls through ``execute_use_case`` — so RLS scoping and
validation are identical to a human doing it.

Two of the canonical-playlist constructors (``create``/``update``) require a
``MetricConfigProvider``. The executors take it from
``use_cases/_shared/metric_config.py::default_metric_config()`` — the single
home for that sanctioned application→infrastructure bridge — so this module's
import graph stays inward-only.
"""

from collections.abc import Container, Mapping
from uuid import UUID

from src.application.chat.dispatchers._common import (
    commit,
    confirmed,
    opt_int,
    opt_str,
    plural,
    project_playlist,
    propose_action,
    require_choice,
    require_str,
    require_uuid,
    require_uuid_list,
    user_text,
)
from src.application.chat.dispatchers._targets import (
    load_playlist,
    load_tracks,
    name_lines,
    quoted,
    track_label,
)
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.use_cases._shared.metric_config import default_metric_config
from src.application.use_cases.add_playlist_tracks import (
    AddPlaylistTracksCommand,
    AddPlaylistTracksUseCase,
)
from src.application.use_cases.create_canonical_playlist import (
    CreateCanonicalPlaylistCommand,
    CreateCanonicalPlaylistUseCase,
)
from src.application.use_cases.delete_canonical_playlist import (
    DeleteCanonicalPlaylistCommand,
    DeleteCanonicalPlaylistUseCase,
)
from src.application.use_cases.remove_playlist_entries import (
    RemovePlaylistEntriesCommand,
    RemovePlaylistEntriesUseCase,
)
from src.application.use_cases.reorder_playlist_entries import (
    ReorderPlaylistEntriesCommand,
    ReorderPlaylistEntriesUseCase,
)
from src.application.use_cases.repair_unresolved_entries import (
    RepairUnresolvedEntriesCommand,
    RepairUnresolvedEntriesUseCase,
)
from src.application.use_cases.update_canonical_playlist import (
    UpdateCanonicalPlaylistCommand,
    UpdateCanonicalPlaylistUseCase,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import ToolExecutionError

# Shared commit-time failure messages for the playlist and entry use cases.
_PLAYLIST_NOT_FOUND = (
    "The playlist no longer exists — it may have been deleted since this action "
    "was proposed. Re-check the playlist and try again."
)
_PLAYLIST_INVALID_PREFIX = "The playlist operation is no longer valid"
_ENTRY_NOT_FOUND = (
    "The playlist, an entry, or a track no longer exists — it may have changed "
    "since this action was proposed. Refetch the playlist and try again."
)
_ENTRY_INVALID_PREFIX = "The entry operation is no longer valid"

# ---------------------------------------------------------------------------
# Tool 1: manage_playlist  (create | update | delete)
# ---------------------------------------------------------------------------

_PLAYLIST_OPERATIONS = ("create", "update", "delete")

MANAGE_PLAYLIST_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": list(_PLAYLIST_OPERATIONS),
            "description": (
                "Which playlist operation to perform. 'create' makes a new empty "
                "playlist (needs name; optional description). 'update' renames or "
                "redescribes an existing playlist WITHOUT touching its tracks "
                "(needs playlist_id and at least one of name/description). "
                "'delete' permanently removes a playlist (destructive; needs "
                "playlist_id)."
            ),
        },
        "playlist_id": {
            "type": "string",
            "description": (
                "UUID of the canonical playlist. Required for update and delete."
            ),
        },
        "name": {
            "type": "string",
            "description": (
                "Playlist name. Required for create; optional new name for update."
            ),
        },
        "description": {
            "type": "string",
            "description": (
                "Playlist description. Optional for create; optional new "
                "description for update."
            ),
        },
    },
    "required": ["operation"],
    "additionalProperties": False,
}


async def _propose_create(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    name = require_str(tool_input, "name")
    description = opt_str(tool_input, "description")
    changes = ["It starts empty"]
    if description is not None:
        changes.append(f"Its description is {quoted(description)}")
    details: JsonDict = {
        "operation": "create",
        "name": name,
        "description": description,
        "changes": changes,
    }
    return await propose_action(
        ctx,
        "manage_playlist",
        tool_input,
        f"Create playlist {quoted(name)}",
        details,
        label="Create playlist",
    )


async def _propose_update(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    playlist_id = require_uuid(tool_input, "playlist_id")
    name = opt_str(tool_input, "name")
    description = opt_str(tool_input, "description")
    if name is None and description is None:
        raise ToolExecutionError(
            "update requires at least one of 'name' or 'description' to change."
        )
    playlist = await load_playlist(ctx, playlist_id)
    changes: list[str] = []
    if name is not None:
        changes.append(f"The name becomes {quoted(name)}")
    if description is not None:
        changes.append(f"The description becomes {quoted(description)}")
    changes.append("Its tracks stay as they are")
    details: JsonDict = {
        "operation": "update",
        "playlist_id": str(playlist_id),
        "name": name,
        "description": description,
        "changes": changes,
    }
    return await propose_action(
        ctx,
        "manage_playlist",
        tool_input,
        f"Update playlist {quoted(playlist.name)}",
        details,
        label="Update playlist",
    )


async def _propose_delete(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    playlist_id = require_uuid(tool_input, "playlist_id")
    playlist = await load_playlist(ctx, playlist_id)
    count = len(playlist.entries)
    details: JsonDict = {
        "operation": "delete",
        "playlist_id": str(playlist_id),
        "changes": [
            f"It holds {count} track{plural(count)}, which stay in your library"
        ],
        "severity": "destructive",
        "warning": "You can't undo this.",
    }
    return await propose_action(
        ctx,
        "manage_playlist",
        tool_input,
        f"Delete playlist {quoted(playlist.name)}",
        details,
        label="Delete playlist",
    )


async def handle_manage_playlist(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose one playlist operation — nothing mutates until the user confirms.

    Coerces the per-operation fields up front so an unparseable value can never
    sit in a pending action, then stores a confirmation card. Missing/invalid
    fields raise ``ToolExecutionError`` naming what is required so the model
    self-corrects in the same turn.
    """
    operation = require_choice(tool_input, "operation", _PLAYLIST_OPERATIONS)
    if operation == "create":
        return await _propose_create(tool_input, ctx)
    if operation == "update":
        return await _propose_update(tool_input, ctx)
    return await _propose_delete(tool_input, ctx)


async def _exec_create(action: PendingAction, user_id: str) -> JsonValue:
    from src.domain.entities.track import TrackList

    d = action.details
    description = d["description"]
    command = CreateCanonicalPlaylistCommand(
        user_id=user_id,
        name=str(d["name"]),
        tracklist=TrackList(),
        description=str(description) if description is not None else None,
    )
    use_case = CreateCanonicalPlaylistUseCase(metric_config=default_metric_config())
    result = await commit(
        lambda uow: use_case.execute(command, uow),
        user_id,
        not_found=_PLAYLIST_NOT_FOUND,
        invalid_prefix=_PLAYLIST_INVALID_PREFIX,
    )
    return confirmed(action, "create", playlist=project_playlist(result.playlist))


async def _exec_update(action: PendingAction, user_id: str) -> JsonValue:
    from src.domain.entities.track import TrackList

    d = action.details
    name = d["name"]
    description = d["description"]
    # Empty tracklist + name/description → the use case takes its metadata-only
    # path (update_canonical_playlist.py:190-198), preserving existing entries.
    command = UpdateCanonicalPlaylistCommand(
        user_id=user_id,
        playlist_id=str(d["playlist_id"]),
        new_tracklist=TrackList(),
        playlist_name=str(name) if name is not None else None,
        playlist_description=str(description) if description is not None else None,
    )
    use_case = UpdateCanonicalPlaylistUseCase(metric_config=default_metric_config())
    result = await commit(
        lambda uow: use_case.execute(command, uow),
        user_id,
        not_found=_PLAYLIST_NOT_FOUND,
        invalid_prefix=_PLAYLIST_INVALID_PREFIX,
    )
    return confirmed(action, "update", playlist=project_playlist(result.playlist))


async def _exec_delete(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    # The chat two-phase confirm IS the gate, so force_delete bypasses the
    # external-connection warning the use case would otherwise raise.
    command = DeleteCanonicalPlaylistCommand(
        user_id=user_id,
        playlist_id=str(d["playlist_id"]),
        force_delete=True,
    )
    result = await commit(
        lambda uow: DeleteCanonicalPlaylistUseCase().execute(command, uow),
        user_id,
        not_found=_PLAYLIST_NOT_FOUND,
        invalid_prefix=_PLAYLIST_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "delete",
        deleted_playlist_id=str(result.deleted_playlist_id),
        deleted_playlist_name=user_text(result.deleted_playlist_name),
        tracks_count=result.tracks_count,
    )


async def exec_manage_playlist(action: PendingAction, user_id: str) -> JsonValue:
    """Commit the proposed playlist operation through its use case.

    Re-validates at commit time: a playlist that changed or vanished between
    propose and confirm surfaces as an actionable ``ToolExecutionError``
    (``NotFoundError`` → gone; ``ValueError`` → a use-case guard) rather than a
    raw failure.
    """
    d = action.details
    operation = str(d["operation"])
    if operation == "create":
        return await _exec_create(action, user_id)
    if operation == "update":
        return await _exec_update(action, user_id)
    return await _exec_delete(action, user_id)


# ---------------------------------------------------------------------------
# Tool 2: manage_playlist_entries  (add | remove | reorder | repair)
# ---------------------------------------------------------------------------

_ENTRY_OPERATIONS = ("add", "remove", "reorder", "repair")

MANAGE_PLAYLIST_ENTRIES_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "enum": list(_ENTRY_OPERATIONS),
            "description": (
                "Which entry operation to perform. 'add' appends canonical tracks "
                "(needs playlist_id and track_ids; optional 0-based position). "
                "'remove' drops entries by their ENTRY ids (needs playlist_id and "
                "entry_ids). 'reorder' sets the whole order (needs playlist_id and "
                "entry_ids as the complete ordered list). 'repair' re-resolves "
                "unresolved entries against known track mappings (needs "
                "playlist_id)."
            ),
        },
        "playlist_id": {
            "type": "string",
            "description": "UUID of the canonical playlist. Required for every operation.",
        },
        "track_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "UUIDs of canonical TRACKS to append (duplicates allowed). "
                "Required for add."
            ),
        },
        "entry_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "UUIDs of playlist ENTRIES (from query_playlists detail entries — "
                "NOT track ids). For remove: the entries to drop. For reorder: the "
                "playlist's complete entry-id list in the desired order."
            ),
        },
        "position": {
            "type": "integer",
            "description": (
                "add only: 0-based index to insert at. Omit to append to the end."
            ),
        },
    },
    "required": ["operation"],
    "additionalProperties": False,
}


async def _propose_add(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    playlist_id = require_uuid(tool_input, "playlist_id")
    track_ids = require_uuid_list(tool_input, "track_ids")
    position: int | None = None
    if tool_input.get("position") is not None:
        position = opt_int(
            tool_input, "position", default=0, minimum=0, maximum=1_000_000
        )
    playlist = await load_playlist(ctx, playlist_id)
    tracks = await load_tracks(ctx, track_ids)
    where = "at the end" if position is None else f"at position {position + 1}"
    count = len(track_ids)
    details: JsonDict = {
        "operation": "add",
        "playlist_id": str(playlist_id),
        "track_ids": [str(t) for t in track_ids],
        "position": position,
        "changes": [
            *name_lines([track_label(track) for track in tracks]),
            f"Added {where}",
        ],
    }
    return await propose_action(
        ctx,
        "manage_playlist_entries",
        tool_input,
        f"Add {count} track{plural(count)} to {quoted(playlist.name)}",
        details,
        label=f"Add track{plural(count)}",
    )


async def _propose_remove(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    playlist_id = require_uuid(tool_input, "playlist_id")
    entry_ids = require_uuid_list(tool_input, "entry_ids")
    playlist = await load_playlist(ctx, playlist_id)
    entries = {entry.id: entry for entry in playlist.entries}
    _require_entries(entry_ids, entries)
    count = len(entry_ids)
    details: JsonDict = {
        "operation": "remove",
        "playlist_id": str(playlist_id),
        "entry_ids": [str(e) for e in entry_ids],
        "changes": name_lines([
            quoted(entries[entry_id].display_title) for entry_id in entry_ids
        ]),
    }
    return await propose_action(
        ctx,
        "manage_playlist_entries",
        tool_input,
        f"Remove {count} track{plural(count)} from {quoted(playlist.name)}",
        details,
        label=f"Remove track{plural(count)}",
    )


async def _propose_reorder(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    playlist_id = require_uuid(tool_input, "playlist_id")
    entry_ids = require_uuid_list(tool_input, "entry_ids")
    playlist = await load_playlist(ctx, playlist_id)
    entries = {entry.id: entry for entry in playlist.entries}
    _require_entries(entry_ids, entries)
    if len(entry_ids) != len(entries):
        raise ToolExecutionError(
            f"reorder needs all {len(entries)} entry_ids of the playlist, each "
            f"once; got {len(entry_ids)}."
        )
    first = quoted(entries[entry_ids[0]].display_title)
    details: JsonDict = {
        "operation": "reorder",
        "playlist_id": str(playlist_id),
        "entry_ids": [str(e) for e in entry_ids],
        "changes": [
            f"All {len(entry_ids)} tracks get a new order, starting with {first}"
        ],
    }
    return await propose_action(
        ctx,
        "manage_playlist_entries",
        tool_input,
        f"Reorder {quoted(playlist.name)}",
        details,
        label="Reorder playlist",
    )


async def _propose_repair(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    playlist_id = require_uuid(tool_input, "playlist_id")
    playlist = await load_playlist(ctx, playlist_id)
    count = len(playlist.unresolved_entries)
    details: JsonDict = {
        "operation": "repair",
        "playlist_id": str(playlist_id),
        "changes": [
            f"{count} unmatched track{plural(count)} are looked up in your library"
        ],
    }
    return await propose_action(
        ctx,
        "manage_playlist_entries",
        tool_input,
        f"Repair {quoted(playlist.name)}",
        details,
        label="Repair playlist",
    )


def _require_entries(entry_ids: list[UUID], entries: Container[UUID]) -> None:
    """Refuse ids that are not entries of the playlist, such as track ids."""
    if missing := [str(e) for e in entry_ids if e not in entries]:
        raise ToolExecutionError(
            f"The playlist has no entries with these ids: {', '.join(missing)}. "
            "entry_ids come from query_playlists detail; they are not track ids."
        )


async def handle_manage_playlist_entries(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    """Propose one entry operation — nothing mutates until the user confirms.

    Coerces the per-operation fields up front so an unparseable id can never sit
    in a pending action, then stores a confirmation card. Missing/invalid fields
    raise ``ToolExecutionError`` naming what is required so the model
    self-corrects in the same turn.
    """
    operation = require_choice(tool_input, "operation", _ENTRY_OPERATIONS)
    if operation == "add":
        return await _propose_add(tool_input, ctx)
    if operation == "remove":
        return await _propose_remove(tool_input, ctx)
    if operation == "reorder":
        return await _propose_reorder(tool_input, ctx)
    return await _propose_repair(tool_input, ctx)


async def _exec_add(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    raw_position = d.get("position")
    command = AddPlaylistTracksCommand(
        user_id=user_id,
        playlist_id=require_uuid(d, "playlist_id"),
        track_ids=require_uuid_list(d, "track_ids"),
        position=int(raw_position) if isinstance(raw_position, int) else None,
    )
    result = await commit(
        lambda uow: AddPlaylistTracksUseCase().execute(command, uow),
        user_id,
        not_found=_ENTRY_NOT_FOUND,
        invalid_prefix=_ENTRY_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "add",
        added=result.added,
        playlist=project_playlist(result.playlist),
    )


async def _exec_remove(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = RemovePlaylistEntriesCommand(
        user_id=user_id,
        playlist_id=require_uuid(d, "playlist_id"),
        entry_ids=require_uuid_list(d, "entry_ids"),
    )
    result = await commit(
        lambda uow: RemovePlaylistEntriesUseCase().execute(command, uow),
        user_id,
        not_found=_ENTRY_NOT_FOUND,
        invalid_prefix=_ENTRY_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "remove",
        removed=result.removed,
        playlist=project_playlist(result.playlist),
    )


async def _exec_reorder(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = ReorderPlaylistEntriesCommand(
        user_id=user_id,
        playlist_id=require_uuid(d, "playlist_id"),
        entry_ids=require_uuid_list(d, "entry_ids"),
    )
    result = await commit(
        lambda uow: ReorderPlaylistEntriesUseCase().execute(command, uow),
        user_id,
        not_found=_ENTRY_NOT_FOUND,
        invalid_prefix=_ENTRY_INVALID_PREFIX,
    )
    return confirmed(action, "reorder", playlist=project_playlist(result.playlist))


async def _exec_repair(action: PendingAction, user_id: str) -> JsonValue:
    d = action.details
    command = RepairUnresolvedEntriesCommand(
        user_id=user_id,
        playlist_id=require_uuid(d, "playlist_id"),
    )
    result = await commit(
        lambda uow: RepairUnresolvedEntriesUseCase().execute(command, uow),
        user_id,
        not_found=_ENTRY_NOT_FOUND,
        invalid_prefix=_ENTRY_INVALID_PREFIX,
    )
    return confirmed(
        action,
        "repair",
        repaired=result.repaired,
        still_unresolved=result.still_unresolved,
    )


async def exec_manage_playlist_entries(
    action: PendingAction, user_id: str
) -> JsonValue:
    """Commit the proposed entry operation through its use case.

    Re-validates at commit time: a playlist/entry/track that changed or vanished
    between propose and confirm surfaces as an actionable ``ToolExecutionError``
    (``NotFoundError`` → gone/stale; ``ValueError`` → a use-case guard) rather
    than a raw failure.
    """
    d = action.details
    operation = str(d["operation"])
    if operation == "add":
        return await _exec_add(action, user_id)
    if operation == "remove":
        return await _exec_remove(action, user_id)
    if operation == "reorder":
        return await _exec_reorder(action, user_id)
    return await _exec_repair(action, user_id)


SPECS: list[dict[str, object]] = [
    {
        "name": "manage_playlist",
        "description": (
            "Call this to propose creating, renaming, or deleting a canonical "
            "playlist. Renaming or redescribing leaves the playlist's tracks "
            "untouched; deleting is destructive and permanent. To change which "
            "tracks a playlist holds, use manage_playlist_entries instead."
        ),
        "input_schema": MANAGE_PLAYLIST_INPUT_SCHEMA,
        "dispatch": handle_manage_playlist,
        "use_cases": (
            "CreateCanonicalPlaylistUseCase",
            "UpdateCanonicalPlaylistUseCase",
            "DeleteCanonicalPlaylistUseCase",
        ),
        "kind": "write",
        "executor": exec_manage_playlist,
    },
    {
        "name": "manage_playlist_entries",
        "description": (
            "Call this to propose changing a canonical playlist's entries — "
            "appending tracks, removing or reordering entries, or repairing "
            "unresolved ones. Entry ids come from query_playlists detail "
            "entries and are NOT track ids."
        ),
        "input_schema": MANAGE_PLAYLIST_ENTRIES_INPUT_SCHEMA,
        "dispatch": handle_manage_playlist_entries,
        "use_cases": (
            "AddPlaylistTracksUseCase",
            "RemovePlaylistEntriesUseCase",
            "ReorderPlaylistEntriesUseCase",
            "RepairUnresolvedEntriesUseCase",
        ),
        "kind": "write",
        "executor": exec_manage_playlist_entries,
    },
]
