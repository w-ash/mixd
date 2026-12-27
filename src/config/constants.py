"""Application constants for non-configurable values.

This module contains system constants that should not be user-configurable,
such as HTTP status codes, API format specifications, and business rule limits.

For user-configurable values, see settings.py instead.
"""

from datetime import timedelta
from typing import Final, Literal

# Workflow progress tracking types
type Phase = Literal["fetch", "enrich", "match", "query", "save", "sync"]
type NodeType = Literal[
    "source", "enricher", "destination", "filter", "sorter", "selector", "combiner"
]
"""Workflow node categories. Single source of truth: the node registry derives
its valid category set from this alias, and every consumer imports it."""

type SubOperationOutcome = Literal["succeeded", "skipped_unchanged", "failed"]
"""Per-item verdict a batch sub-operation reports on itself.

Single source of truth across the layers that never import each other: the
application-layer producer types its ``outcome`` argument with it, the SSE
schema aliases it for the wire, and the API-layer narrower drops anything
outside it.
"""


class HTTPStatus:
    """HTTP status range boundaries for connector error classification.

    Uses range constants (not individual codes) because ErrorClassifier
    categorizes responses by range (4xx = client, 5xx = server) rather
    than matching specific status codes. stdlib http.HTTPStatus provides
    individual codes but not the range boundaries needed here.
    """

    INTERNAL_SERVER_ERROR: Final = 500
    SERVER_ERROR_MAX: Final = 600
    CLIENT_ERROR_MIN: Final = 400
    CLIENT_ERROR_MAX: Final = 500


class SpotifyConstants:
    """Spotify API format specifications and validation constants."""

    SEARCH_DEFAULT_LIMIT: Final = 5  # candidates a caller gets without asking
    SEARCH_MAX_LIMIT: Final = 10  # max results per search query (Feb 2026 API)
    LIBRARY_CONTAINS_BATCH_SIZE: Final = (
        40  # /me/library/contains max per request (Feb 2026 API)
    )
    TRACKS_BATCH_SIZE: Final = 50  # GET /tracks?ids= max ids per request
    ALBUMS_BATCH_SIZE: Final = 20  # GET /albums?ids= max ids per request
    FALLBACK_SIMILARITY_THRESHOLD: Final[float] = 0.7
    # The full evaluation is not artist-proof: with the shipped MatchingConfig,
    # artist disagreement costs only ~7 of 100 confidence points, so a
    # same-title recording by an unrelated artist can clear the auto-accept bar
    # (measured: "Johnny Cash - Hurt" vs Nine Inch Nails' "Hurt" scored 93).
    # A durable SEARCH_FALLBACK substitution therefore also requires the
    # candidate's artist to resemble the hint's. 0.6 absorbs "feat."/"The"/
    # collaboration formatting; unrelated artists score near zero.
    FALLBACK_ARTIST_SIMILARITY_THRESHOLD: Final[float] = 0.6


class BusinessLimits:
    """Business logic limits and thresholds that should not be user-configurable."""

    # Identity
    DEFAULT_USER_ID: Final = "default"

    # API pagination
    DEFAULT_PAGE_SIZE: Final = 50
    MIN_SEARCH_LENGTH: Final = 2

    # Import processing
    MAX_UPLOAD_BYTES: Final = 100 * 1024 * 1024  # 100 MB
    # Whole-queue bounds for the multi-file GDPR upload. The deploy target is a
    # shared-cpu-2x / 1GB machine with no mounted volume, so every queued file
    # sits on the ephemeral rootfs until its turn — these caps bound that
    # footprint. Starting points per the v0.10.2.6 spec; revisit with usage.
    MAX_QUEUED_UPLOAD_BYTES: Final = 500 * 1024 * 1024  # 500 MB
    MAX_QUEUE_ENTRIES: Final = 25
    # Statement budget for bulk import/rebuild statements; OLTP keeps the 30s
    # connection default set in ``db_connection._set_connection_timeouts``.
    BULK_IMPORT_STATEMENT_TIMEOUT: Final = "300s"

    # User-facing library limits
    DEFAULT_LIBRARY_QUERY_LIMIT: Final = 50_000  # default for liked/played source nodes
    MAX_USER_LIMIT: Final = 1_000_000  # sanity guard for limit params


class SSEConstants:
    """Server-Sent Events operational constants."""

    GRACE_PERIOD_SECONDS: Final = 30  # cleanup delay after operation completes
    MAX_CONCURRENT_OPERATIONS: Final = 3  # each holds a task, a stream, a DB session


class WorkflowConstants:
    """Workflow execution constants: asyncio.timeout budgets and run lifecycle.

    Per-node timeout budgets enforced via ``asyncio.timeout()`` in
    ``build_flow``'s execution loop. Source/enricher/destination nodes call
    external APIs and need generous timeouts. Transform nodes (filter, sort,
    select) are pure in-memory — 60s is a safety margin, not expected duration.
    """

    SOURCE_TIMEOUT_SECONDS: Final = 300  # 5min — external API fetches
    ENRICHER_TIMEOUT_SECONDS: Final = 300  # 5min — batch API enrichment
    TRANSFORM_TIMEOUT_SECONDS: Final = 60  # 1min — pure transforms (safety)
    DESTINATION_TIMEOUT_SECONDS: Final = 300  # 5min — external API writes

    # Run status lifecycle:
    #   PENDING → RUNNING → COMPLETED | FAILED | CANCELLED | CRASHED
    # FAILED  = the workflow's own logic raised (user-fixable).
    # CRASHED = the worker died out from under the run (OOM/SIGTERM/loop-block) —
    #           an operational event, distinct triage from FAILED.
    RUN_STATUS_PENDING: Final = "pending"
    RUN_STATUS_RUNNING: Final = "running"
    RUN_STATUS_COMPLETED: Final = "completed"
    RUN_STATUS_FAILED: Final = "failed"
    RUN_STATUS_CANCELLED: Final = "cancelled"
    RUN_STATUS_CRASHED: Final = "crashed"

    # Terminal states — once a run reaches one, no further status write is
    # permitted. The run-state write guard enforces first-writer-wins against
    # these to prevent last-writer-wins corruption when the completion path and
    # the sweeper race on the same row.
    RUN_STATUSES_TERMINAL: Final[frozenset[str]] = frozenset({
        RUN_STATUS_COMPLETED,
        RUN_STATUS_FAILED,
        RUN_STATUS_CANCELLED,
        RUN_STATUS_CRASHED,
    })
    # Fail-class states — both "logic broke" (failed) and "worker died"
    # (crashed) roll up as failures in run-level summaries and dashboards.
    RUN_STATUSES_FAIL_CLASS: Final[frozenset[str]] = frozenset({
        RUN_STATUS_FAILED,
        RUN_STATUS_CRASHED,
    })
    # Active (in-flight) states — a run not yet in a terminal state. The
    # ``uq_workflow_runs_active`` partial unique index uses this same set to
    # enforce at most one active run per workflow, so the cross-workflow
    # "what's running now" query and the DB constraint stay in lockstep.
    RUN_STATUSES_ACTIVE: Final[frozenset[str]] = frozenset({
        RUN_STATUS_PENDING,
        RUN_STATUS_RUNNING,
    })

    # Run liveness — shared by the heartbeat emitter (interface) and the stale
    # sweeper (application) so the threshold is always a multiple of the
    # interval, never a drifting hardcoded value.
    HEARTBEAT_INTERVAL_SECONDS: Final = 5
    # Misses tolerated before a silent run is reaped as CRASHED. Floor of 3 keeps
    # at least Temporal's 3:1 heartbeat:timeout safety margin; 12 preserves the
    # historical 60s threshold (5s x 12).
    HEARTBEAT_STALE_MULTIPLE: Final = 12
    # Cap rows transitioned per sweep cycle so a large backlog can't make one
    # tick unbounded (mirrors Prefect's late-run batch cap).
    SWEEP_MAX_BATCH: Final = 400

    # Error message limits (matches DB column String(2000))
    ERROR_MESSAGE_MAX_LENGTH: Final = 2000
    SSE_ERROR_MAX_LENGTH: Final = 500

    # Cancellation diagnostic message (DB + SSE)
    CANCELLED_BY_SERVER_MESSAGE: Final = "Cancelled by server (possible reload)"

    # Preview
    PREVIEW_OUTPUT_LIMIT: Final = 20

    # Output track metric columns (max shown in web UI tables)
    MAX_OUTPUT_METRIC_COLUMNS: Final = 5

    # SSE event type names
    SSE_EVENT_RUN_ACCEPTED: Final = "run_accepted"
    SSE_EVENT_NODE_STATUS: Final = "node_status"
    SSE_EVENT_STARTED: Final = "started"
    SSE_EVENT_PROGRESS: Final = "progress"
    SSE_EVENT_SUB_OPERATION_STARTED: Final = "sub_operation_started"
    SSE_EVENT_SUB_PROGRESS: Final = "sub_progress"
    SSE_EVENT_SUB_OPERATION_COMPLETED: Final = "sub_operation_completed"
    SSE_EVENT_COMPLETE: Final = "complete"
    SSE_EVENT_ERROR: Final = "error"
    SSE_EVENT_PREVIEW_COMPLETE: Final = "preview_complete"


class SchedulerConstants:
    """Non-tunable operational bounds for the workflow/sync scheduler.

    User-tunable knobs (poll interval, concurrency, catchup, min-interval,
    stuck-start timeout) live in ``settings.scheduler`` — see
    ``SchedulerConfig``. These are fixed bounds the operator should not need
    to change. Error-message truncation reuses
    ``WorkflowConstants.ERROR_MESSAGE_MAX_LENGTH`` (don't redefine it).
    """

    # Cap schedules claimed per poll tick so a large due-backlog can't make one
    # tick unbounded (mirrors WorkflowConstants.SWEEP_MAX_BATCH).
    DUE_BATCH_MAX: Final = 400

    # pg_try_advisory_xact_lock key guarding the per-tick poll. Taken at the top of
    # each tick's poll transaction so only one instance scans/reaps that tick (no
    # N-fold redundant cross-tenant scans across replicas); it auto-releases when
    # the transaction ends, so there's no long-lived lock to leak. The atomic
    # mark_schedule_started claim — not this lock — is what prevents double-dispatch.
    # The value is the ASCII for "mixd" (0x6D697864), a fixed arbitrary bigint.
    POLL_LOCK_KEY: Final = 0x6D697864


class TokenConstants:
    """Fixed values for the OAuth token seam."""

    # pg_advisory_xact_lock class id for the per-(user, service) single-flight
    # token-refresh guard (token_refresh_lock.py). The two-int overload takes
    # (class_id, obj_id) as signed int4s: this is the fixed class half, ASCII
    # "tokn" (0x746F6B6E); the obj half is derived from (service, user_id).
    # Distinct key space from POLL_LOCK_KEY's one-arg bigint overload.
    REFRESH_LOCK_CLASS: Final = 0x746F6B6E


class TrackConstants:
    """Fixed values for the canonical-track write seam."""

    # pg_advisory_xact_lock class id for the per-user canonical-track ingest
    # lock (track/ingest_lock.py), which serializes the two writers that race
    # on the tracks identity keys. The two-int overload takes
    # (class_id, obj_id) as signed int4s: this is the fixed class half, ASCII
    # "trki" (0x74726B69); the obj half is derived from user_id. Distinct key
    # space from TokenConstants.REFRESH_LOCK_CLASS and POLL_LOCK_KEY.
    INGEST_LOCK_CLASS: Final = 0x74726B69


class ArtistConstants:
    """Fixed values for the artist group seam."""

    # pg_advisory_xact_lock class id for the per-user lock that serializes the
    # writers of artist groups (artist/groups.py). ASCII "artg" (0x61727467).
    GROUP_LOCK_CLASS: Final = 0x61727467


class PlaylistConstants:
    """Fixed values for the seam that writes to a service's playlists."""

    # pg_advisory_xact_lock class id for the lock that lets one run at a time write
    # to a playlist (playlist/connector.py). ASCII "plwr" (0x706C7772).
    WRITE_LOCK_CLASS: Final = 0x706C7772

    # How long a run can hold that lock while it asks nothing of the database: longer
    # than any push takes, and short enough that one that hangs lets the others in.
    LONGEST_WRITE: Final = "30min"

    # So long after a write of mixd's, fewer songs at the service mean that it doesn't
    # show them all yet. Later they mean that the user took some out.
    SONGS_SHOW_WITHIN: Final = timedelta(minutes=15)

    # The most new songs that one workflow step sends to a service that can't remove
    # them, unless the step says more. Only the user can take them out, by hand.
    MAX_NEW_SONGS: Final = 100


class PlayConstants:
    """Fixed values for the play projection seam."""

    # pg_advisory_xact_lock class id for the per-user lock that serializes the
    # projection of a user's plays (track/plays.py). ASCII "plpr" (0x706C7072).
    PROJECTION_LOCK_CLASS: Final = 0x706C7072


class ReviewStatus:
    """Status of a match review item in the review queue."""

    PENDING: Final = "pending"
    ACCEPTED: Final = "accepted"
    REJECTED: Final = "rejected"


class ConnectorPriority:
    """Connector preference order for metadata sourcing."""

    ORDER: Final[tuple[str, ...]] = ("spotify", "lastfm", "musicbrainz")


class IntegrityConstants:
    """Data integrity monitoring thresholds."""

    STALE_REVIEW_DAYS: Final = 30  # pending reviews older than this are flagged


class LastFMConstants:
    """Last.fm API format specifications and processing constants."""

    RECENT_TRACKS_PAGE_SIZE: Final = 200  # hard API limit per page
    FULL_HISTORY_LIMIT: Final = 10000  # above this, use full-history pagination


def truncate_error_message(msg: str, max_len: int) -> str:
    """Truncate an error message, appending an indicator when content is lost."""
    if len(msg) <= max_len:
        return msg
    suffix = " … [truncated]"
    return msg[: max_len - len(suffix)] + suffix
