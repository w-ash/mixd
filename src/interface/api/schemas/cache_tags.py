"""Cache-invalidation tag vocabulary — what a long operation stales (v0.11.4).

One table, keyed by ``operation_type``, because ``operation_type`` is already the
granular name of *what ran*: every ``launch_sse_operation`` caller passes one,
every ``OperationRun`` row stores one, and every sync has ``sync:<target>``.
Nothing needs declaring at a callsite, and no operation can run without naming
itself.

Tags name **resource families the API serves** — not endpoints, not tables — so
this lives in the interface layer beside the wire schemas that carry it, next to
``OperationStatusLiteral``. Values track the generated Orval router groups so the
web client's path-to-tag rules stay mechanical, with three deliberate splits:
``connector-playlists`` (it proxies a live third-party API — never refetch it on
spec), ``workflow-catalog`` (the node catalog is the largest static payload in the
app and no mutation dirties it), and ``checkpoints``/``import-queue`` (the rest of
``imports`` is the upload queue, whose keys the client already owns).

The ``Literal`` is load-bearing: it is what makes the generated OpenAPI enum, and
therefore the web client's ``CacheTag`` union, one vocabulary rather than two.

**Asymmetric by design.** An extra tag costs one refetch of an already-mounted
query; a missing tag costs a user reading stale data and reloading. Every row
below errs toward including.
"""

from collections.abc import Mapping
from typing import Final, Literal

from src.application.use_cases._shared.sync_targets import sync_targets
from src.domain.entities.operations import SyncKind

CacheTag = Literal[
    "albums",
    "artists",
    "assistant",
    "checkpoints",
    "connector-playlists",
    "connectors",
    "import-queue",
    "operation-runs",
    "playlist-assignments",
    "playlists",
    "plays",
    "reviews",
    "schedules",
    "settings",
    "stats",
    "tags",
    "tracks",
    "workflow-catalog",
    "workflow-runs",
    "workflows",
]

# Every SSE-tracked operation appends an ``operation_runs`` row, so the activity
# list is stale the moment any of them settles. Folded into the shared
# constants rather than repeated on fifteen rows.
_RUN_LOG: Final[tuple[CacheTag, ...]] = ("operation-runs",)

# A play import ingests plays, materialises canonical tracks, and advances the
# service's sync checkpoint — and that checkpoint is where the connector card's
# ``last_synced_at`` comes from (``routes/connectors.py::_last_synced_by_service``),
# which is exactly the non-obvious edge a per-callsite key list keeps missing.
_PLAY_IMPORT: Final[tuple[CacheTag, ...]] = (
    *_RUN_LOG,
    "plays",
    "tracks",
    "checkpoints",
    "connectors",
    "stats",
)

# By what the sync moves, so a new service needs no row. A scheduled run moves
# ``last_run_at`` and ``consecutive_failures`` on its schedule too, and every run
# of a target has the same type, so each kind has ``schedules``.
SYNC_TOUCHES: Final[Mapping[SyncKind, tuple[CacheTag, ...]]] = {
    "plays": (*_PLAY_IMPORT, "schedules"),
    # Writes liked-state onto canonical tracks and advances the likes checkpoint.
    # No plays ingested.
    "likes": (
        *_RUN_LOG,
        "tracks",
        "checkpoints",
        "connectors",
        "stats",
        "schedules",
    ),
    # Pushes local likes OUT. Nothing local changes but the export checkpoint,
    # and therefore the card's freshness line.
    "likes_export": (*_RUN_LOG, "checkpoints", "connectors", "schedules"),
    # Rates and tags the songs that were added to a playlist with a rule.
    "playlist_rules": (
        *_RUN_LOG,
        "playlist-assignments",
        "connector-playlists",
        "tracks",
        "tags",
        "checkpoints",
        "stats",
        "schedules",
    ),
}

# Anything moving tracks between a canonical playlist and a connector one: the
# playlist, its entries, its links, and the browse row's ``import_status``.
_PLAYLIST_WRITE: Final[tuple[CacheTag, ...]] = (
    *_RUN_LOG,
    "playlists",
    "connector-playlists",
)

OPERATION_TOUCHES: Final[Mapping[str, tuple[CacheTag, ...]]] = {
    # An uploaded export file: same ingest path as a sync of plays, same writes.
    "import_play_file": (*_PLAY_IMPORT, "import-queue"),
    # Creates a canonical Playlist + PlaylistLink per imported playlist; new
    # tracks land canonically too, and the library totals move.
    "import_connector_playlists": (*_PLAYLIST_WRITE, "tracks", "stats"),
    "sync_playlist_link": _PLAYLIST_WRITE,
    # Reprojects the play ledger, which restates every track's play counts —
    # and the library filters on those (``min_plays``, ``played_within_days``),
    # so ``tracks`` is not optional here. ``dry_run`` writes nothing — tagged
    # anyway; see the module docstring's asymmetry note.
    "rebuild_play_history": (*_RUN_LOG, "plays", "tracks", "stats"),
    # Workflow runs write ``workflow_runs``, not ``operation_runs``. The activity
    # list also reads ``workflow-runs``, so they need no ``operation-runs`` tag.
    # They reach destinations, which are playlists.
    "workflow_run": ("workflow-runs", "workflows", "playlists", "tracks", "stats"),
    # A preview skips DESTINATION writes only: its source nodes still commit
    # canonical rows (see application-patterns.md § Preview use cases), so a
    # preview that pulls in new tracks moves the library and the dashboard. It
    # is a deliberate toolbar action, not a keystroke, so the refetch is cheap.
    "workflow_preview": ("tracks", "stats"),
    # Minting creates artist rows and fills the credits that name them, so the
    # artist list appears where it was empty and every track's credits gain
    # their ids.
    "artist_minting": (*_RUN_LOG, "artists", "tracks"),
}

# Families whose own rows advance once per completed child of a parented run —
# the import queue's manifest, and nothing else. A parent stream carries these
# per item; the full set rides the parent's own terminal, once.
PER_ITEM_TOUCHES: Final[frozenset[CacheTag]] = frozenset({"import-queue"})


def per_item_touches_for(operation_type: str) -> tuple[CacheTag, ...]:
    """The subset of ``operation_type``'s tags cheap enough to fire per child.

    A thirteen-file export would otherwise invalidate plays, tracks and stats
    thirteen times over on the drain's stream.
    """
    return tuple(tag for tag in touches_for(operation_type) if tag in PER_ITEM_TOUCHES)


def touches_for(operation_type: str) -> tuple[CacheTag, ...]:
    """Which resource families ``operation_type`` stales. Unknown yields empty.

    Unknown is silent on purpose: inventing tags for an untagged operation would
    be the guess this table exists to replace. ``test_cache_tags.py`` stops the
    unknown set from growing.
    """
    spec = sync_targets().get(operation_type.removeprefix("sync:"))
    return (
        SYNC_TOUCHES[spec.kind] if spec else OPERATION_TOUCHES.get(operation_type, ())
    )
