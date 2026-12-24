"""Long-running operation tools (Epic 3) — propose half only.

These tools start background operations (imports, playlist sync, bulk
assignment apply, workflow runs, enrichment). Launching an operation is interface-layer work
(``launch_sse_operation`` needs the operation registry, progress broker, and
background dispatch), so these tools carry no application-layer ``executor``;
they are ``launches_operation`` writes. Confirmation runs them through the
``OperationLauncher`` the FastAPI chat route injects, which reads the ``details``
this module stores, calls the matching interface launcher, and returns the
``{operation_id, run_id}`` handle the chat panel subscribes to over the existing
``/operations/{id}/progress`` SSE.

The ``details`` contract each propose stores (consumed by the interface launcher):

- ``run_workflow`` — ``{operation, workflow_id}``
- ``import_connector_playlists`` — ``{operation, connector_name, identifiers, sync_direction, force}``
- ``apply_playlist_assignments`` — ``{operation, connector_name?, assignment_ids?}``
- ``sync_playlist_link`` — ``{operation, link_id, direction_override?, confirm_token?}``
- ``import_data`` — ``{operation, source, limit?, username?, force?}``
- ``rebuild_play_history`` — ``{operation, dry_run}``
- ``enrich_artists``, ``enrich_albums`` — ``{operation, limit?, refresh_older_than_days}``
- ``mint_artists`` — ``{operation, limit?, dry_run}``
"""

from collections.abc import Mapping

from src.application.chat.dispatchers._common import (
    opt_bool,
    opt_choice,
    opt_int,
    opt_str,
    plural,
    propose_action,
    require_choice,
    require_str,
    require_str_list,
    require_uuid,
    require_uuid_list,
)
from src.application.chat.dispatchers._targets import (
    FORCED_FETCH,
    assignment_text,
    connector_label,
    connector_playlist_names,
    direction_text,
    load_assignments,
    load_link,
    load_workflow,
    name_lines,
    quoted,
)
from src.application.chat.protocols import ToolContext
from src.domain.entities.playlist import SPOTIFY_CONNECTOR
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import ToolExecutionError

# SyncDirection supports pull/push only. The Spotify GDPR-export import stays
# out of chat — its route ingests an uploaded file, which chat can't supply —
# but the recently-played API import needs no file, so it is offered here.
_SYNC_DIRECTIONS = ("pull", "push")
_IMPORT_LABELS = {
    "lastfm_history": "your Last.fm plays",
    "spotify_likes": "your Spotify likes",
    "spotify_recent": "your recent Spotify plays",
}
_IMPORT_SOURCES = tuple(_IMPORT_LABELS)

# --- run_workflow -----------------------------------------------------------

RUN_WORKFLOW_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "workflow_id": {
            "type": "string",
            "description": "UUID of the saved workflow to run (from list_user_workflows).",
        },
    },
    "required": ["workflow_id"],
    "additionalProperties": False,
}


async def handle_run_workflow(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    workflow_id = require_uuid(tool_input, "workflow_id")
    workflow = await load_workflow(ctx, workflow_id)
    details: JsonDict = {
        "operation": "run_workflow",
        "workflow_id": str(workflow_id),
        "changes": ["It runs the version that is saved when you confirm"],
    }
    return await propose_action(
        ctx,
        "run_workflow",
        tool_input,
        f"Run workflow {quoted(workflow.definition.name)}",
        details,
        label="Run workflow",
    )


# --- import_connector_playlists ---------------------------------------------

IMPORT_CONNECTOR_PLAYLISTS_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "connector": {
            "type": "string",
            "description": "Connector name, e.g. 'spotify'.",
        },
        "identifiers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "External connector playlist identifiers to import as canonical.",
        },
        "sync_direction": {
            "type": "string",
            "enum": list(_SYNC_DIRECTIONS),
            "description": "Sync direction for the created link (default pull).",
        },
        "force": {
            "type": "boolean",
            "description": "Re-import even if unchanged since last import.",
        },
    },
    "required": ["connector", "identifiers"],
    "additionalProperties": False,
}


async def handle_import_connector_playlists(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    connector = require_str(tool_input, "connector")
    identifiers = require_str_list(tool_input, "identifiers")
    direction = opt_choice(tool_input, "sync_direction", _SYNC_DIRECTIONS, "pull")
    count = len(identifiers)
    service = connector_label(connector)
    names = await connector_playlist_names(ctx, connector, identifiers)
    force = opt_bool(tool_input, "force", default=False)
    changes = [*name_lines(names), direction_text(direction, service)]
    if force:
        changes.append(FORCED_FETCH)
    details: JsonDict = {
        "operation": "import_connector_playlists",
        "connector_name": connector,
        "identifiers": identifiers,
        "sync_direction": direction,
        "force": force,
        "changes": changes,
    }
    return await propose_action(
        ctx,
        "import_connector_playlists",
        tool_input,
        f"Import {count} playlist{plural(count)} from {service}",
        details,
        label=f"Import playlist{plural(count)}",
    )


# --- apply_playlist_assignments ---------------------------------------------

APPLY_PLAYLIST_ASSIGNMENTS_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "connector": {
            "type": "string",
            "description": "Connector name whose assignments to apply (default spotify).",
        },
        "assignment_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Specific assignment UUIDs to apply; omit to apply all.",
        },
    },
    "additionalProperties": False,
}


async def handle_apply_playlist_assignments(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    connector = opt_str(tool_input, "connector") or SPOTIFY_CONNECTOR
    service = connector_label(connector)
    raw_ids = tool_input.get("assignment_ids")
    assignment_ids = (
        require_uuid_list(tool_input, "assignment_ids") if raw_ids is not None else None
    )
    if assignment_ids:
        count = len(assignment_ids)
        rows = await load_assignments(ctx, assignment_ids)
        if any(playlist.connector_name != connector for _, playlist in rows):
            services = {connector_label(p.connector_name) for _, p in rows}
            raise ToolExecutionError(
                f"One call applies the rules of one service. These are for "
                f"{', '.join(sorted(services))}; 'connector' says {service}."
            )
        description = f"Apply {count} {service} playlist rule{plural(count)}"
        changes = name_lines([
            f"{quoted(playlist.display_name)} "
            f"{assignment_text(row.action_type, row.action_value)}"
            for row, playlist in rows
        ])
    else:
        description = f"Apply all your {service} playlist rules"
        changes = ["Each one tags or rates the tracks of its playlist"]
    details: JsonDict = {
        "operation": "apply_playlist_assignments",
        "connector_name": connector,
        "assignment_ids": [str(i) for i in assignment_ids] if assignment_ids else None,
        "changes": changes,
    }
    return await propose_action(
        ctx,
        "apply_playlist_assignments",
        tool_input,
        description,
        details,
        label="Apply rules",
    )


# --- sync_playlist_link -----------------------------------------------------

SYNC_PLAYLIST_LINK_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "link_id": {
            "type": "string",
            "description": "UUID of the playlist link to sync (from query_playlist_links).",
        },
        "direction_override": {
            "type": "string",
            "enum": list(_SYNC_DIRECTIONS),
            "description": "Override the link's configured sync direction for this run.",
        },
        "confirm_token": {
            "type": "string",
            "description": (
                "The confirm_token from a query_playlist_links preview_sync when "
                "the sync is flagged as removing many tracks. Pass it to proceed."
            ),
        },
    },
    "required": ["link_id"],
    "additionalProperties": False,
}


async def handle_sync_playlist_link(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    link_id = require_uuid(tool_input, "link_id")
    direction = (
        require_choice(tool_input, "direction_override", _SYNC_DIRECTIONS)
        if tool_input.get("direction_override") is not None
        else None
    )
    link, playlists = await load_link(ctx, link_id)
    # The direction on the card is the one to run, even if the link changes first.
    direction = direction or link.sync_direction.value
    details: JsonDict = {
        "operation": "sync_playlist_link",
        "link_id": str(link_id),
        "direction_override": direction,
        "confirm_token": opt_str(tool_input, "confirm_token"),
        "changes": [
            direction_text(
                direction,
                connector_label(link.connector_name),
            )
        ],
    }
    return await propose_action(
        ctx,
        "sync_playlist_link",
        tool_input,
        f"Sync {playlists}",
        details,
        label="Sync playlists",
    )


# --- import_data ------------------------------------------------------------

IMPORT_DATA_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "source": {
            "type": "string",
            "enum": list(_IMPORT_SOURCES),
            "description": (
                "What to import: 'lastfm_history' (Last.fm play history), "
                "'spotify_likes' (liked tracks), or 'spotify_recent' (the ~50 "
                "most recent Spotify plays — use this for today's listening)."
            ),
        },
        "username": {
            "type": "string",
            "description": "Last.fm username (required for lastfm_history).",
        },
        "limit": {
            "type": "integer",
            "description": "Cap the number of items imported (1-50000). Omit for all.",
        },
        "force": {
            "type": "boolean",
            "description": "Re-import from the beginning rather than resuming a checkpoint.",
        },
    },
    "required": ["source"],
    "additionalProperties": False,
}


async def handle_import_data(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    source = require_choice(tool_input, "source", _IMPORT_SOURCES)
    username = opt_str(tool_input, "username")
    if source == "lastfm_history" and not username:
        raise ToolExecutionError("'username' is required to import Last.fm history")
    # 0 is the "no cap" sentinel -> None (import all); a real cap is 1-50000.
    limit = opt_int(tool_input, "limit", default=0, minimum=1, maximum=50000)
    force = opt_bool(tool_input, "force", default=False)
    changes = ["It starts from the beginning" if force else "It adds what is new"]
    if limit:
        changes.append(f"It stops after {limit:,}")
    if source == "lastfm_history" and username:
        changes.append(f"The Last.fm account is {quoted(username)}")
    details: JsonDict = {
        "operation": "import_data",
        "source": source,
        "username": username,
        "limit": limit or None,
        "force": force,
        "changes": changes,
    }
    return await propose_action(
        ctx,
        "import_data",
        tool_input,
        f"Import {_IMPORT_LABELS[source]}",
        details,
        label="Start import",
    )


# --- rebuild_play_history ---------------------------------------------------

REBUILD_PLAY_HISTORY_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "dry_run": {
            "type": "boolean",
            "description": (
                "Preview the diff (create/update/merge/delete counts) without "
                "writing any changes."
            ),
        },
    },
    "additionalProperties": False,
}


async def handle_rebuild_play_history(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    dry_run = opt_bool(tool_input, "dry_run", default=False)
    details: JsonDict = {
        "operation": "rebuild_play_history",
        "dry_run": dry_run,
        "changes": [
            "Your plays are worked out again from the imported records",
            "Nothing is saved"
            if dry_run
            else "Some plays can change, merge or go away",
        ],
    }
    return await propose_action(
        ctx,
        "rebuild_play_history",
        tool_input,
        "Preview a rebuild of your play history"
        if dry_run
        else "Rebuild your play history",
        details,
        label="Preview rebuild" if dry_run else "Rebuild history",
    )


# --- enrich_artists, enrich_albums -------------------------------------------


def _enrich_input_schema(noun: str) -> JsonDict:
    return {
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "description": (
                    f"Cap how many {noun}s this run processes (1-10000). Leave "
                    "it out to process all that are due."
                ),
            },
            "refresh_older_than_days": {
                "type": "integer",
                "description": (
                    f"Also re-check {noun}s whose identity was last resolved more "
                    "than N days ago (default 30)."
                ),
            },
        },
        "additionalProperties": False,
    }


async def _propose_enrichment(
    noun: str, adds: str, tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    # 0 is the "not given" sentinel -> None, which is every one that is due.
    limit = opt_int(tool_input, "limit", default=0, minimum=1, maximum=10000)
    refresh_days = opt_int(
        tool_input, "refresh_older_than_days", default=30, minimum=0, maximum=3650
    )
    scope = f"{limit:,} {noun}{plural(limit)}" if limit else f"all {noun}s due for it"
    operation = f"enrich_{noun}s"
    details: JsonDict = {
        "operation": operation,
        "limit": limit or None,
        "refresh_older_than_days": refresh_days,
        "changes": [f"It adds {adds}"],
    }
    return await propose_action(
        ctx,
        operation,
        tool_input,
        f"Look up {scope} on MusicBrainz",
        details,
        label=f"Look up {noun}s",
    )


async def handle_enrich_artists(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    return await _propose_enrichment(
        "artist", "other names and links to your services", tool_input, ctx
    )


async def handle_enrich_albums(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    return await _propose_enrichment(
        "album",
        "covers, track order and links to your services",
        tool_input,
        ctx,
    )


# --- mint_artists ------------------------------------------------------------

MINT_ARTISTS_INPUT_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {
        "limit": {
            "type": "integer",
            "description": "Cap how many tracks are walked (1-100000). Omit for all.",
        },
        "dry_run": {
            "type": "boolean",
            "description": "Report what would be minted without writing anything.",
        },
    },
    "additionalProperties": False,
}


async def handle_mint_artists(
    tool_input: Mapping[str, JsonValue], ctx: ToolContext
) -> JsonValue:
    # 0 is the "no cap" sentinel -> None (walk the whole library).
    limit = opt_int(tool_input, "limit", default=0, minimum=1, maximum=100000)
    dry_run = opt_bool(tool_input, "dry_run", default=False)
    scope = f"{limit:,} track{plural(limit)}" if limit else "every track"
    details: JsonDict = {
        "operation": "mint_artists",
        "limit": limit or None,
        "dry_run": dry_run,
        "changes": [
            "The artists come from the credits your services gave",
            "Nothing is saved" if dry_run else "Artists you already have are reused",
        ],
    }
    return await propose_action(
        ctx,
        "mint_artists",
        tool_input,
        f"{'Preview' if dry_run else 'Create'} artists from {scope}",
        details,
        label="Preview artists" if dry_run else "Create artists",
    )


SPECS: list[dict[str, object]] = [
    {
        "name": "run_workflow",
        "description": (
            "Call this to run one of the user's saved workflows now — pass its "
            "workflow_id. It starts a background run and returns live progress. "
            "Use query_workflow_history afterward to check the result."
        ),
        "input_schema": RUN_WORKFLOW_INPUT_SCHEMA,
        "dispatch": handle_run_workflow,
        "use_cases": ("RunWorkflowUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "import_connector_playlists",
        "description": (
            "Call this to import external connector playlists (e.g. Spotify) into "
            "Mixd as canonical playlists — pass the connector and the playlist "
            "identifiers from query_playlists. It runs in the background with "
            "progress."
        ),
        "input_schema": IMPORT_CONNECTOR_PLAYLISTS_INPUT_SCHEMA,
        "dispatch": handle_import_connector_playlists,
        "use_cases": ("ImportConnectorPlaylistsAsCanonicalUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "apply_playlist_assignments",
        "description": (
            "Call this to apply tag/preference assignment rules across the "
            "library, populating playlists in bulk — omit assignment_ids to apply "
            "all, or pass specific ones. It runs in the background with "
            "progress."
        ),
        "input_schema": APPLY_PLAYLIST_ASSIGNMENTS_INPUT_SCHEMA,
        "dispatch": handle_apply_playlist_assignments,
        "use_cases": ("ApplyPlaylistAssignmentsUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "sync_playlist_link",
        "description": (
            "Call this to run a playlist sync link now — pass its link_id from "
            "query_playlist_links. When a sync would remove many tracks it needs "
            "the confirm_token from a preview_sync first. It runs in the "
            "background with progress."
        ),
        "input_schema": SYNC_PLAYLIST_LINK_INPUT_SCHEMA,
        "dispatch": handle_sync_playlist_link,
        "use_cases": ("SyncPlaylistLinkUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "import_data",
        "description": (
            "Call this to import listening data from a connector — Last.fm play "
            "history, Spotify likes, or the ~50 most recent Spotify plays "
            "(use that one for today's listening). Pass the source (and a "
            "username for Last.fm). It runs in the background with progress."
        ),
        "input_schema": IMPORT_DATA_INPUT_SCHEMA,
        "dispatch": handle_import_data,
        "use_cases": ("ImportTracksUseCase", "ImportLikesUseCase"),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "rebuild_play_history",
        "description": (
            "Call this to re-derive the user's entire canonical play history "
            "from the imported observation ledger — converging duplicates and "
            "refreshing merged fields. Pass dry_run=true to preview the diff "
            "first. It runs in the background with progress."
        ),
        "input_schema": REBUILD_PLAY_HISTORY_INPUT_SCHEMA,
        "dispatch": handle_rebuild_play_history,
        "use_cases": ("RebuildPlayHistoryUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "enrich_artists",
        "description": (
            "Call this to resolve the user's artists against MusicBrainz — "
            "filling in MBIDs, alternate names and per-service links so artist "
            "pages and cross-service matching work. It runs in the background "
            "with progress and works through every artist that is due, which can "
            "take many hours. It saves as it goes, and a new run continues an "
            "interrupted one. Pass a limit to do a slice first."
        ),
        "input_schema": _enrich_input_schema("artist"),
        "dispatch": handle_enrich_artists,
        "use_cases": ("EnrichArtistsUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "enrich_albums",
        "description": (
            "Call this to resolve the user's albums against MusicBrainz and "
            "complete them from Spotify — filling in release groups, album "
            "types, cover art and track order so album pages are complete. "
            "It runs in the background with progress and works through every "
            "album that is due, which can take many hours. It saves as it goes, "
            "and a new run continues an interrupted one. Pass a limit to do a "
            "slice first."
        ),
        "input_schema": _enrich_input_schema("album"),
        "dispatch": handle_enrich_albums,
        "use_cases": ("EnrichAlbumsUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
    {
        "name": "mint_artists",
        "description": (
            "Call this when the user's artist list is empty or missing artists "
            "even though their tracks have credits — it mints canonical artists "
            "from the service artist ids already stored against the library, "
            "which is what a library imported before v0.12.1 needs. Touches no "
            "network. It runs in the background with progress."
        ),
        "input_schema": MINT_ARTISTS_INPUT_SCHEMA,
        "dispatch": handle_mint_artists,
        "use_cases": ("MintArtistsUseCase",),
        "kind": "write",
        "launches_operation": True,
    },
]
