"""Set or clear the user's preference on a batch of tracks in one transaction.

One track, a selection, and an Undo with mixed old states are the same request.
``plan_preference_changes()`` in the domain layer decides which changes apply. A change
by hand can also ask for likes back at the services (``_shared/likes_from.py``).
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.event_log import apply_with_event_log
from src.application.use_cases._shared.likes_from import follow_ratings_by_hand
from src.application.use_cases._shared.track_guard import require_owned_tracks
from src.domain.entities.preference import (
    PreferenceState,
    plan_preference_changes,
)
from src.domain.entities.sourced_metadata import MetadataSource
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class PreferenceChange:
    track_id: UUID
    state: PreferenceState | None  # None = clear the preference


@define(frozen=True, slots=True)
class SetTrackPreferencesCommand:
    """Input for a batch of preference changes.

    When a track occurs more than once, its last change is the one that counts.
    """

    user_id: str
    changes: Sequence[PreferenceChange]
    source: MetadataSource
    preferred_at: datetime


@define(frozen=True, slots=True)
class PreferenceOutcome:
    """The stored state of one track after the batch, and whether it changed."""

    track_id: UUID
    state: PreferenceState | None
    changed: bool


@define(frozen=True, slots=True)
class SetTrackPreferencesResult:
    """One outcome per distinct track, in request order."""

    outcomes: list[PreferenceOutcome]

    @property
    def changed_count(self) -> int:
        return sum(outcome.changed for outcome in self.outcomes)


@define(slots=True)
class SetTrackPreferencesUseCase:
    async def execute(
        self,
        command: SetTrackPreferencesCommand,
        uow: UnitOfWorkProtocol,
    ) -> SetTrackPreferencesResult:
        """Apply the batch.

        Raises:
            NotFoundError: If a track does not exist or belongs to another
                user. No change in the batch is written.
        """
        desired: dict[UUID, tuple[PreferenceState | None, datetime]] = {
            change.track_id: (change.state, command.preferred_at)
            for change in command.changes
        }
        track_ids = list(desired)

        async with uow:
            await require_owned_tracks(uow, track_ids, user_id=command.user_id)

            pref_repo = uow.get_preference_repository()
            existing = await pref_repo.get_preferences(
                track_ids, user_id=command.user_id, for_update=True
            )

            to_set, events = plan_preference_changes(
                desired, existing, user_id=command.user_id, source=command.source
            )
            to_remove = [e.track_id for e in events if e.new_state is None]
            if to_set:
                await pref_repo.set_preferences(to_set, user_id=command.user_id)
            if to_remove:
                await pref_repo.remove_preferences(to_remove, user_id=command.user_id)
            if command.source == "manual":
                await follow_ratings_by_hand(events, uow, user_id=command.user_id)
            _ = await apply_with_event_log(
                uow,
                changed=bool(events),
                events=events,
                add_events=pref_repo.add_events,
                user_id=command.user_id,
            )

            changed: dict[UUID, PreferenceState | None] = {
                e.track_id: e.new_state for e in events
            }
            stored: dict[UUID, PreferenceState | None] = {
                tid: pref.state for tid, pref in existing.items()
            }
            stored |= changed
            return SetTrackPreferencesResult(
                outcomes=[
                    PreferenceOutcome(
                        track_id=tid, state=stored.get(tid), changed=tid in changed
                    )
                    for tid in track_ids
                ]
            )


async def run_set_track_preferences(
    user_id: str, changes: Sequence[PreferenceChange]
) -> SetTrackPreferencesResult:
    """Record the user's own choices: source ``manual``, dated now."""
    from src.application.runner import execute_use_case

    command = SetTrackPreferencesCommand(
        user_id=user_id,
        changes=changes,
        source="manual",
        preferred_at=datetime.now(UTC),
    )
    return await execute_use_case(
        lambda uow: SetTrackPreferencesUseCase().execute(command, uow),
        user_id=user_id,
    )
