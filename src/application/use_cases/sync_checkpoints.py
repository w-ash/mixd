"""Where each sync target stands, for the Sync page, the CLI and the assistant."""

from datetime import UTC, datetime
from typing import Final

from attrs import define

from src.application.services.play_poll_policy import newest_scrobble
from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases._shared.sync_targets import (
    SyncTargetSpec,
    require_sync_target,
    sync_targets,
)
from src.application.use_cases.export_likes import count_exports
from src.domain.entities import SyncCheckpoint, SyncCheckpointStatus
from src.domain.entities.connector import PlayPolling
from src.domain.entities.operations import PollHealth, SyncKind
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.domain.services.play_poll_decision import (
    PollState,
    cap_for,
    poll_health,
)

_OF_LIKES: Final[frozenset[SyncKind]] = frozenset({"likes", "likes_export"})


@define(frozen=True, slots=True)
class GetSyncCheckpointStatusCommand:
    """Whose checkpoints, and of which target. No target means all of them."""

    user_id: str
    target: str | None = None


@define(slots=True)
class GetSyncCheckpointStatusUseCase:
    """Reads the checkpoint status of the sync targets."""

    async def execute(
        self, command: GetSyncCheckpointStatusCommand, uow: UnitOfWorkProtocol
    ) -> list[SyncCheckpointStatus]:
        """Get the statuses in a fixed number of queries, whatever the number of targets.

        Raises:
            ValueError: If no connector has the target.
        """
        targets = (
            sync_targets()
            if command.target is None
            else {command.target: require_sync_target(command.target)}
        )
        async with uow:
            checkpoints = await uow.get_checkpoint_repository().list_for_user(
                command.user_id
            )
            by_key = {(c.service, c.entity_type): c for c in checkpoints}
            last_scrobble = newest_scrobble(checkpoints)
            liked_on = sorted({
                spec.service for spec in targets.values() if spec.kind in _OF_LIKES
            })
            like_repo = uow.get_like_repository()
            counts = await like_repo.count_liked_tracks_by_service(
                liked_on, user_id=command.user_id
            )
            to_send, to_take_back = await count_exports(
                [s.service for s in targets.values() if s.kind == "likes_export"],
                uow,
                user_id=command.user_id,
            )
            return [
                _build_status(
                    target,
                    spec,
                    checkpoint := by_key.get((spec.service, spec.kind)),
                    local_count=counts.get(spec.service, 0)
                    if spec.kind in _OF_LIKES and checkpoint is not None
                    else None,
                    unsent_count=to_send.get(spec.service)
                    if spec.kind == "likes_export"
                    else None,
                    to_take_back_count=to_take_back.get(spec.service)
                    if spec.kind == "likes_export"
                    else None,
                    last_scrobble=last_scrobble,
                )
                for target, spec in targets.items()
            ]


@define(frozen=True, slots=True)
class _PollStatus:
    """The polling half of a checkpoint's status, or all-None for one that isn't."""

    last_polled_at: datetime | None = None
    effective_interval_seconds: int | None = None
    health: PollHealth | None = None
    possible_gap: bool = False


def _build_status(
    target: str,
    spec: SyncTargetSpec,
    checkpoint: SyncCheckpoint | None,
    *,
    local_count: int | None,
    unsent_count: int | None,
    to_take_back_count: int | None,
    last_scrobble: datetime | None,
) -> SyncCheckpointStatus:
    """Assemble one checkpoint's read model from already-loaded rows."""
    polling = default_connector_catalog().describe(spec.service).play_polling
    poll = (
        _poll_status(polling, checkpoint, last_scrobble)
        if polling is not None and checkpoint is not None and spec.kind == "plays"
        else _PollStatus()
    )
    return SyncCheckpointStatus(
        target=target,
        service=spec.service,
        last_sync_timestamp=checkpoint.last_timestamp if checkpoint else None,
        has_previous_sync=checkpoint is not None
        and checkpoint.last_timestamp is not None,
        local_count=local_count,
        remote_total=checkpoint.remote_total if checkpoint else None,
        unsent_count=unsent_count,
        to_take_back_count=to_take_back_count,
        last_polled_at=poll.last_polled_at,
        effective_interval_seconds=poll.effective_interval_seconds,
        poll_health=poll.health,
        possible_gap=poll.possible_gap,
    )


def _poll_status(
    polling: PlayPolling, checkpoint: SyncCheckpoint, last_scrobble: datetime | None
) -> _PollStatus:
    """Polling status of a service whose plays mixd polls.

    The other checkpoints report nothing rather than a misleading "never polled" —
    they are not *supposed* to be polled, and rendering them as overdue would be a
    false alarm.

    Health cannot be derived from ``last_polled_at`` alone: under adaptive
    backoff a 20-hour-old check is healthy at the daily floor and broken at the
    sole-observer cap, so the interval it was judged against travels with it.
    """
    now = datetime.now(UTC)
    state = PollState.from_json(checkpoint.poll_state)
    # Through the domain's own selector rather than re-deriving the rule here:
    # if "redundant" ever means something else, the poller and this health
    # surface must change together, or a checkpoint reads "healthy" against an
    # interval the poller is no longer using — which is the entire reason the
    # interval travels with the status.
    cap = cap_for(polling, last_scrobble=last_scrobble, now=now)
    interval = state.effective_interval_seconds(cap_seconds=cap)
    return _PollStatus(
        last_polled_at=checkpoint.last_polled_at,
        effective_interval_seconds=interval,
        health=poll_health(
            now=now,
            last_polled_at=checkpoint.last_polled_at,
            effective_interval_seconds=interval,
        ),
        possible_gap=state.possible_gap,
    )


async def get_sync_checkpoint_statuses(
    user_id: str, target: str | None = None
) -> list[SyncCheckpointStatus]:
    """Get the status of one target, or of all of them, in a single session."""
    from src.application.runner import execute_use_case

    command = GetSyncCheckpointStatusCommand(user_id=user_id, target=target)
    return await execute_use_case(
        lambda uow: GetSyncCheckpointStatusUseCase().execute(command, uow),
        user_id=user_id,
    )
