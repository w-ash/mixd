"""OperationRun domain entity.

Persistent audit row for every long-running SSE operation. The seam-level
recorder (``application/services/operation_run_recorder.py``) writes one
row at kickoff with ``status="running"`` and updates it on terminal
events with the final status, merged counts, and any accumulated issues.

Counts and issues are intentionally JSONB-shaped because each operation
type defines its own payload (failed track vs. conflict vs. rate-limit
skip). Normalize when a third consumer needs to query across types.
"""

from datetime import datetime
from typing import Final, Literal
from uuid import UUID, uuid7

from attrs import define, field

from .shared import JsonDict, empty_json_map, utc_now_factory

# ``partial`` sits between ``complete`` and ``error``: the run did real work AND
# recorded per-item errors (see ``OperationResult.is_partial_failure``). It is a
# presentation refinement of the audit row only — every failure *signal* consumer
# (the scheduler's ``sync_result_failed``, the CLI) still reads
# ``OperationResult.is_failure``, which a partial run sets exactly as before.
# Mirrored by the API's ``OperationStatusLiteral`` and the
# ``ck_operation_runs_valid_status`` CHECK constraint — all three must agree.
type OperationStatus = Literal["running", "complete", "partial", "error", "cancelled"]

# Terminal statuses that mean "some items did not land". Both are retry candidates:
# a partial import is the *typical* one — most items succeeded, a named few didn't.
FAILED_STATUSES: Final[frozenset[str]] = frozenset({"error", "partial"})

# Operation types whose audit row carries enough to reconstruct a targeted
# "retry the failed items" run — connector config in ``request_params`` plus
# per-playlist ids in ``issues``. Domain business rule (per domain-purity): the
# single place that decides what is retryable.
_RETRYABLE_OPERATION_TYPES: Final[frozenset[str]] = frozenset({
    "import_connector_playlists",
    # Enrichment is resumable rather than item-targeted: each entity's own row
    # holds the resume marker, so a retry is the same run again and it picks up
    # where the last one stopped.
    "album_enrichment",
    "artist_enrichment",
    # Artist minting is resumable the same way: a minted credit stops being
    # NULL, so it leaves the candidate query and a retry is the same run again.
    "artist_minting",
})

# Operation types that a server restart may cut off. Such a run saves its work
# in small steps and the next one continues it, so it does not block a deploy.
INTERRUPTIBLE_OPERATION_TYPES: Final[frozenset[str]] = frozenset({
    "album_enrichment",
    "artist_enrichment",
})


def _empty_issues() -> list[JsonDict]:
    """Typed factory for the ``issues`` field default."""
    return []


@define(frozen=True, slots=True)
class OperationRun:
    """One row per SSE-backed operation run."""

    user_id: str
    operation_type: str
    started_at: datetime
    status: OperationStatus
    ended_at: datetime | None = None
    counts: JsonDict = field(factory=empty_json_map)
    issues: list[JsonDict] = field(factory=_empty_issues)
    # Parameters to re-invoke this operation (connector_name + sync_direction for
    # an import), so "Retry failed only" can rebuild the call from the row. Failed
    # item identifiers come from ``issues``; this carries only connector config
    # (strings) — never UUIDs or user_id (the retry route re-derives the owner).
    request_params: JsonDict = field(factory=empty_json_map)
    # The SSE stream key for this run, when launched via the SSE seam. Lets the
    # snapshot / active-operations endpoints resolve it and re-attach the stream.
    operation_id: str | None = None
    # Provenance: the schedule that fired this run, if any (None for runs the
    # user kicked off directly). ON DELETE SET NULL preserves history.
    triggered_by_schedule_id: UUID | None = None
    # Attribution: who initiated this run — "manual" (the user, default),
    # "assistant" (an AI-agent-launched background operation), or "schedule".
    # Surfaced in the run log so an agent-initiated op is visible without
    # trusting one's memory of the chat.
    initiated_by: str = "manual"
    # Finer-grained provenance beside ``initiated_by``: which surface asked for
    # this run — "web", "mcp", or "workflow:<run_id>". A demand-driven play poll
    # is otherwise indistinguishable from any other unattended one, and "why did
    # this fire?" is the first question the run log has to answer for polls.
    trigger_detail: str | None = None
    created_at: datetime = field(factory=utc_now_factory)
    updated_at: datetime = field(factory=utc_now_factory)
    id: UUID = field(factory=uuid7)

    @property
    def failed_connector_identifiers(self) -> list[str]:
        """Connector-playlist ids of the failed items, read from ``issues``.

        The retry path re-invokes the import with exactly this subset.
        """
        return [
            str(issue["connector_playlist_identifier"])
            for issue in self.issues
            if issue.get("connector_playlist_identifier")
        ]

    @property
    def is_retryable(self) -> bool:
        """Whether a targeted "retry the failed items" run can be rebuilt from
        this row alone — the single source of truth for both the retry route's
        409 gate and the ``retryable`` flag the UI reads.
        """
        return (
            self.status in FAILED_STATUSES
            and self.operation_type in _RETRYABLE_OPERATION_TYPES
            and bool(self.request_params.get("connector_name"))
            and bool(self.request_params.get("sync_direction"))
            and bool(self.failed_connector_identifiers)
        )
