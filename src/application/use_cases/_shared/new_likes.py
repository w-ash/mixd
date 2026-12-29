"""Store likes that a service has and mixd has not seen, and rate their songs."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from src.domain.entities.connector import ConnectorDescriptor
from src.domain.entities.preference import (
    PreferenceState,
    plan_preference_changes,
    turned_down_since,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

_EVER: Final = datetime.min.replace(tzinfo=UTC)


async def record_new_likes(
    likes: Mapping[UUID, datetime | None],
    service: ConnectorDescriptor,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    set_after: datetime | None = None,
) -> None:
    """Store new likes, by song with the date of each, and rate the songs by them.

    A song is worth at least what the connector declares. If the user turned it down
    by hand after the like, that rating stands, and the next export takes the like back
    where mixd sends likes to the service.

    A service that gives no date leaves the order open: then a song that was turned
    down keeps both, its rating and the like. ``set_after`` settles it, if the caller
    knows that no like is older.

    The caller passes only likes that are new, and commits.
    """
    if not likes:
        return
    pref_repo = uow.get_preference_repository()
    like_repo = uow.get_like_repository()
    # The ratings are locked before the likes, as a change by hand does it.
    rated = await pref_repo.get_preferences(
        list(likes), user_id=user_id, for_update=True
    )
    _ = await like_repo.save_track_likes_batch(
        [(song, service.name, liked_at) for song, liked_at in likes.items()],
        user_id=user_id,
    )
    worth: PreferenceState | None = service.likes.worth if service.likes else None
    if worth is None:
        return

    now = datetime.now(UTC)
    desired: dict[UUID, tuple[PreferenceState | None, datetime]] = {
        song: (worth, liked_at or now)
        for song, liked_at in likes.items()
        if liked_at or not turned_down_since(rated.get(song), set_after or _EVER)
    }
    to_set, events = plan_preference_changes(
        desired,
        rated,
        user_id=user_id,
        source="service_import",
        new_signals=desired.keys(),
    )
    await pref_repo.set_preferences(to_set, user_id=user_id)
    _ = await pref_repo.add_events(events, user_id=user_id)

    if "likes_export" in service.capabilities:
        await like_repo.ask_removals(
            [
                # Dated by the rating, so that a like set after it is a new one.
                (song, service.name, rated[song].preferred_at)
                for song, (_, liked_at) in desired.items()
                if turned_down_since(rated.get(song), liked_at)
            ],
            user_id=user_id,
        )
