"""Sync preferences from existing likes.

After likes are imported from a service, this use case creates preferences
automatically. What a like is worth, each connector declares (``LikeTraits``). The
likes on a service that mixd reads none from are its own copies, and rate nothing.
Respects source priority via the shared ``plan_preference_changes()`` so
manual or playlist_mapping preferences are never overwritten.

Writes are batched: one ``set_preferences`` and one ``add_events`` call
regardless of how many tracks changed.
"""

from datetime import UTC, datetime
from uuid import UUID

from attrs import Factory, define

from src.application.use_cases._shared.connector_catalog import (
    ConnectorCatalog,
    default_connector_catalog,
)
from src.config import get_logger
from src.domain.entities.preference import (
    PREFERENCE_ORDER,
    PreferenceState,
    plan_preference_changes,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class SyncPreferencesFromLikesCommand:
    user_id: str


@define(frozen=True, slots=True)
class SyncPreferencesFromLikesResult:
    created: int
    upgraded: int
    skipped: int


@define(slots=True)
class SyncPreferencesFromLikesUseCase:
    catalog: ConnectorCatalog = Factory(default_connector_catalog)

    async def execute(
        self,
        command: SyncPreferencesFromLikesCommand,
        uow: UnitOfWorkProtocol,
    ) -> SyncPreferencesFromLikesResult:
        async with uow:
            like_repo = uow.get_like_repository()
            pref_repo = uow.get_preference_repository()

            # Build track_id → (state, preferred_at) from likes across services.
            # The service where a like is worth more wins, then the earliest like.
            desired: dict[UUID, tuple[PreferenceState, datetime]] = {}
            for connector in self.catalog.list_descriptors():
                if connector.likes is None or connector.likes.worth is None:
                    continue
                state = connector.likes.worth
                likes = await like_repo.get_all_liked_tracks(
                    connector.name, user_id=command.user_id
                )
                for like in likes:
                    liked_at = like.liked_at or datetime.now(UTC)
                    prior = desired.get(like.track_id)
                    if (
                        prior is None
                        or PREFERENCE_ORDER[state] > PREFERENCE_ORDER[prior[0]]
                        or (state == prior[0] and liked_at < prior[1])
                    ):
                        desired[like.track_id] = (state, liked_at)

            if not desired:
                return SyncPreferencesFromLikesResult(created=0, upgraded=0, skipped=0)

            existing_prefs = await pref_repo.get_preferences(
                list(desired), user_id=command.user_id
            )

            to_set, events = plan_preference_changes(
                desired,
                existing_prefs,
                user_id=command.user_id,
                source="service_import",
            )
            if to_set:
                await pref_repo.set_preferences(to_set, user_id=command.user_id)
                await pref_repo.add_events(events, user_id=command.user_id)

            created = sum(e.old_state is None for e in events)
            upgraded = len(events) - created
            skipped = len(desired) - len(events)

            await uow.commit()

            logger.info(
                "Preference sync from likes complete",
                created=created,
                upgraded=upgraded,
                skipped=skipped,
            )
            return SyncPreferencesFromLikesResult(
                created=created, upgraded=upgraded, skipped=skipped
            )


async def run_sync_preferences_from_likes(
    user_id: str,
) -> SyncPreferencesFromLikesResult:
    """Sync preferences from likes via execute_use_case."""
    from src.application.runner import execute_use_case

    command = SyncPreferencesFromLikesCommand(user_id=user_id)
    return await execute_use_case(
        lambda uow: SyncPreferencesFromLikesUseCase().execute(command, uow),
        user_id=user_id,
    )
