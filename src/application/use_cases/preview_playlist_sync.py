"""Preview the changes a playlist sync would make — pure read-only, no side effects.

Delegates to ``PlaylistReconciliationEngine.preview``, which fetches the real
remote state fresh and diffs it against the canonical (resolving read-only, so a
preview never ingests). This replaces the old preview that diffed against a stale
local cache — and against the canonical itself for push links.
"""

from uuid import UUID

from attrs import define, field

from src.application.services.playlist_reconciliation_engine import (
    PlaylistReconciliationEngine,
)
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_editor,
)
from src.application.use_cases._shared.metric_config import (
    default_metric_config,
)
from src.config import get_logger
from src.domain.entities.playlist_link import SyncDirection
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class PreviewPlaylistSyncCommand:
    """Input: which link to preview sync for, with optional direction override.

    ``playlist_id`` is the parent playlist the caller addressed the link under
    (set by the nested API route). When set, a link belonging to a different
    playlist is reported as missing. Callers that address a link by ID alone
    leave it ``None``.
    """

    user_id: str
    link_id: UUID
    direction_override: SyncDirection | None = None
    playlist_id: UUID | None = None


@define(frozen=True, slots=True)
class PreviewPlaylistSyncResult:
    """Output: what the sync would change (read-only)."""

    tracks_to_add: int = field(default=0)
    tracks_to_remove: int = field(default=0)
    tracks_unchanged: int = field(default=0)
    direction: SyncDirection = field(default=SyncDirection.PUSH)
    connector_name: str = field(default="")
    playlist_name: str = field(default="")
    has_comparison_data: bool = field(default=True)
    safety_flagged: bool = field(default=False)
    safety_message: str | None = field(default=None)
    # The destructive-guard numbers behind ``safety_flagged`` — surfaced so the
    # sync route can build a 409 ``ConfirmationRequiredError`` payload and the
    # web confirm dialog can show "remove N of M (K remain)".
    safety_removals: int = field(default=0)
    safety_total: int = field(default=0)
    safety_remaining: int = field(default=0)
    # Staleness token pinning this exact plan; the client echoes it back on the
    # confirmed sync so a plan that changed since preview is rejected.
    confirm_token: str = field(default="")


@define(slots=True)
class PreviewPlaylistSyncUseCase:
    """Preview what a sync would do without executing it."""

    async def execute(
        self, command: PreviewPlaylistSyncCommand, uow: UnitOfWorkProtocol
    ) -> PreviewPlaylistSyncResult:
        from src.application.use_cases._shared.playlist_resolver import (
            require_playlist_link,
        )

        async with uow:
            link = await require_playlist_link(
                command.link_id,
                uow,
                user_id=command.user_id,
                playlist_id=command.playlist_id,
            )
            direction = command.direction_override or link.sync_direction
            if direction is SyncDirection.PUSH:
                _ = resolve_playlist_editor(link.connector_name, uow)
            canonical = await uow.get_playlist_repository().get_playlist_by_id(
                link.playlist_id, user_id=command.user_id
            )

            engine = PlaylistReconciliationEngine(metric_config=default_metric_config())
            preview = await engine.preview(
                link, direction, uow, user_id=command.user_id
            )

        plan = preview.plan
        return PreviewPlaylistSyncResult(
            tracks_to_add=plan.tracks_to_add,
            tracks_to_remove=plan.tracks_to_remove,
            tracks_unchanged=plan.tracks_unchanged,
            direction=direction,
            connector_name=link.connector_name,
            playlist_name=canonical.name,
            has_comparison_data=True,
            safety_flagged=plan.requires_confirmation,
            safety_message=plan.safety.reason,
            safety_removals=plan.safety.removals,
            safety_total=plan.safety.total_current,
            safety_remaining=plan.safety.remaining_after_sync,
            confirm_token=preview.confirm_token,
        )
