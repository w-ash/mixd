"""Store likes that a service has and mixd has not seen, and rate their songs."""

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from uuid import UUID

from src.application.use_cases._shared.given_ratings import give_ratings
from src.application.use_cases._shared.like_means import turned_down_after_like
from src.domain.entities.connector import ConnectorDescriptor
from src.domain.entities.preference import LikeMeans, turned_down_since
from src.domain.entities.track import TrackLike
from src.domain.repositories.uow import UnitOfWorkProtocol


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

    One that stands undated beside a Nah or Skip is new to the first import that has
    its date, because only the date says which of the two came last.
    """
    if record is None:
        return True
    turned_down_at = record.removal_asked_at or record.taken_back_at
    if liked_at is not None:
        if turned_down_at is None:
            return record.liked_at is None
        return liked_at > turned_down_at
    return (
        record.taken_back_at is not None
        and last_complete is not None
        and last_complete > record.taken_back_at
    )


def is_known_undated(record: TrackLike) -> bool:
    """Whether the like stands on record, and only its date is missing."""
    return (
        record.liked_at is None
        and record.removal_asked_at is None
        and record.taken_back_at is None
    )


async def record_new_likes(
    likes: Mapping[UUID, datetime | None],
    service: ConnectorDescriptor,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    means: LikeMeans,
    set_after: datetime | None = None,
    known_undated: Collection[UUID] = (),
) -> None:
    """Store new likes, by song with the date of each, and rate the songs by them.

    A song gets at least ``means``, the rating that a like there means to the user. If
    the user turned it down by hand after the like, that rating stands, and the next
    export takes the like back where mixd sends likes to the service.

    A service that gives no date leaves the order open: then a song that was turned
    down keeps both, its rating and the like, which is stored without a date.
    ``set_after`` settles it, if the caller knows that no like is older.

    ``known_undated`` are the songs whose like mixd had without its date. The date is
    news only for a song that is turned down. Any other one, the user has rated or
    cleared since, so its rating stands.

    The caller passes only likes that are new, and commits.
    """
    if not likes:
        return
    # The ratings are locked before the likes, as a change by hand does it.
    rated = await uow.get_preference_repository().get_preferences(
        list(likes), user_id=user_id, for_update=True
    )
    now = datetime.now(UTC)
    rated |= await give_ratings(
        {
            song: (means, liked_at)
            for song, liked_at in likes.items()
            if song not in known_undated or turned_down_since(rated.get(song), None)
        },
        rated,
        uow,
        user_id=user_id,
        source="service_import",
        undated_since=set_after,
    )

    like_repo = uow.get_like_repository()
    await like_repo.save_track_likes_batch(
        [
            (
                song,
                service.name,
                liked_at or (None if turned_down_since(rated.get(song), None) else now),
            )
            for song, liked_at in likes.items()
        ],
        user_id=user_id,
    )
    if "likes_export" in service.capabilities:
        await like_repo.ask_removals(
            [
                # Dated by the rating, so that a like set after it is a new one.
                (song, service.name, rated[song].preferred_at, None)
                for song, liked_at in likes.items()
                if turned_down_after_like(rated.get(song), liked_at or now)
            ],
            user_id=user_id,
        )
