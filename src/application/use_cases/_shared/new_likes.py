"""Store likes that a service has and mixd has not seen, and rate their songs."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from src.application.use_cases._shared.like_means import load_like_means
from src.domain.entities.connector import ConnectorDescriptor
from src.domain.entities.preference import (
    PreferenceState,
    TrackPreference,
    plan_preference_changes,
    turned_down_since,
)
from src.domain.entities.track import TrackLike
from src.domain.repositories.uow import UnitOfWorkProtocol

_EVER: Final = datetime.min.replace(tzinfo=UTC)


def is_new_like(
    record: TrackLike | None,
    liked_at: datetime | None,
    *,
    last_complete: datetime | None = None,
) -> bool:
    """Whether a like at a service is one that the user set since mixd last looked.

    A service can show a like for a while after mixd took it back, and an import can
    have read its page before. So one that was taken back is new only if its date is
    later than the rating that asked for that. Without dates, it is new if an import
    that read the whole list since then (``last_complete``) did not see it.
    """
    if record is None:
        return True
    turned_down_at = record.removal_asked_at or record.taken_back_at
    if liked_at is not None:
        return turned_down_at is not None and liked_at > turned_down_at
    return (
        record.taken_back_at is not None
        and last_complete is not None
        and last_complete > record.taken_back_at
    )


async def record_new_likes(
    likes: Mapping[UUID, datetime | None],
    service: ConnectorDescriptor,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    set_after: datetime | None = None,
) -> None:
    """Store new likes, by song with the date of each, and rate the songs by them.

    A song gets at least the rating that a like there means to the user. If the user
    turned it down by hand after the like, that rating stands, and the next export
    takes the like back where mixd sends likes to the service.

    A service that gives no date leaves the order open: then a song that was turned
    down keeps both, its rating and the like. ``set_after`` settles it, if the caller
    knows that no like is older.

    The caller passes only likes that are new, and commits.
    """
    if not likes:
        return
    means = (await load_like_means(uow, user_id=user_id))[service.name]
    # The ratings are locked before the likes, as a change by hand does it.
    rated = await uow.get_preference_repository().get_preferences(
        list(likes), user_id=user_id, for_update=True
    )
    now = datetime.now(UTC)
    desired: dict[UUID, tuple[PreferenceState | None, datetime]] = {
        song: (means, liked_at or now)
        for song, liked_at in likes.items()
        if liked_at or not turned_down_since(rated.get(song), set_after or _EVER)
    }
    rated |= await _rate(desired, rated, uow, user_id=user_id)

    like_repo = uow.get_like_repository()
    _ = await like_repo.save_track_likes_batch(
        [(song, service.name, liked_at) for song, liked_at in likes.items()],
        user_id=user_id,
    )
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


async def _rate(
    desired: Mapping[UUID, tuple[PreferenceState | None, datetime]],
    rated: Mapping[UUID, TrackPreference],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> dict[UUID, TrackPreference]:
    """Store the ratings that the likes give.

    The user can rate a song for the first time meanwhile. That rating stands, and is
    in the answer.
    """
    repo = uow.get_preference_repository()
    to_set, events = plan_preference_changes(
        desired,
        rated,
        user_id=user_id,
        source="service_import",
        new_signals=desired.keys(),
    )
    first = [rating for rating in to_set if rating.track_id not in rated]
    added = await repo.add_first_preferences(first, user_id=user_id)
    missed = {rating.track_id for rating in first} - added
    await repo.set_preferences(
        [rating for rating in to_set if rating.track_id in rated], user_id=user_id
    )
    _ = await repo.add_events(
        [event for event in events if event.track_id not in missed], user_id=user_id
    )
    if not missed:
        return {}
    meanwhile = await repo.get_preferences(
        list(missed), user_id=user_id, for_update=True
    )
    again = {
        song: desired[song]
        for song, rating in meanwhile.items()
        if rating.source != "manual"
    }
    return meanwhile | await _rate(again, meanwhile, uow, user_id=user_id)
