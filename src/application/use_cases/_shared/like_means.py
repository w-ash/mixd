"""What a like means on each service: Yah or Star.

One choice of the user for each service, in both directions: a new like gives at least
that rating, and mixd likes the songs from that rating up. Until the user chooses, the
connector's own default holds.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Final
from uuid import UUID

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.domain.entities.preference import (
    TURNED_DOWN,
    LikeMeans,
    PreferenceEvent,
    PreferenceState,
    TrackPreference,
    states_from,
    turned_down_since,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.repositories.like import LikeRequest
from src.domain.repositories.uow import UnitOfWorkProtocol

# The key in the stored settings. It has only what the user chose.
LIKE_MEANS: Final = "like_means"


def _defaults() -> dict[str, LikeMeans]:
    return {
        service.name: service.likes.means
        for service in default_connector_catalog().list_descriptors()
        if service.likes is not None
    }


def like_means_of(settings: Mapping[str, JsonValue]) -> dict[str, LikeMeans]:
    """What a like means, for every service that mixd reads likes from or sends to."""
    chosen = settings.get(LIKE_MEANS)
    means = _defaults()
    if isinstance(chosen, Mapping):
        for service in means:
            choice = chosen.get(service)
            if choice in ("yah", "star"):
                means[service] = choice
    return means


def with_like_means(settings: JsonDict) -> JsonDict:
    """The settings with an entry for every service that has likes."""
    means: JsonDict = {**like_means_of(settings)}
    return {**settings, LIKE_MEANS: means}


def check_services(services: Iterable[str]) -> None:
    """Refuse a service whose likes mixd neither reads nor sends.

    Raises:
        ValueError: If there is one.
    """
    known = _defaults()
    if unknown := sorted(set(services) - known.keys()):
        raise ValueError(
            f"mixd has no likes of {', '.join(unknown)}; "
            f"it has them of: {', '.join(sorted(known))}"
        )


async def load_like_means(
    uow: UnitOfWorkProtocol, *, user_id: str
) -> dict[str, LikeMeans]:
    """What a like means to the user on each service that has likes."""
    return like_means_of(await uow.get_user_settings_repository().load(user_id))


async def liked_ratings(
    uow: UnitOfWorkProtocol, *, user_id: str
) -> dict[str, tuple[PreferenceState, ...]]:
    """The ratings that mixd likes on each service."""
    means = await load_like_means(uow, user_id=user_id)
    return {service: states_from(lowest) for service, lowest in means.items()}


# Who asks for a like back: a rating by hand that the service doesn't like. Each of the
# three moments has its own condition, because a like is deleted for it.


def _change_speaks_against_it(
    change: PreferenceEvent, liked: Collection[PreferenceState]
) -> bool:
    """The user rated the song while its like was on record.

    Nah and Skip always count. Any other rating counts only if the one before was
    liked there: the user left the like alone under a rating that was too low already.
    """
    return change.new_state in TURNED_DOWN or (
        change.old_state in liked and change.new_state not in liked
    )


def turned_down_after_like(rating: TrackPreference | None, liked_at: datetime) -> bool:
    """An import found a like that is older than the rating.

    Only Nah and Skip count. With a Hmm, nobody can say what the user wants there, and
    the like raises it.
    """
    return turned_down_since(rating, liked_at)


def lowered_on_the_way(
    rating: TrackPreference | None, liked: Collection[PreferenceState]
) -> bool:
    """mixd sent the like for a rating that the user changed meanwhile.

    Each rating that is too low counts, also a Hmm or none at all: the like is mixd's
    own. Only the user clears a rating.
    """
    return rating is None or (rating.source == "manual" and rating.state not in liked)


async def follow_ratings_by_hand(
    changes: Sequence[PreferenceEvent],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> None:
    """Ask for the likes back that the user's own changes speak against.

    A change to a rating that mixd likes on a service ends the request there. So does
    one that leaves Nah and Skip for a rating too low for the service, unless the
    rating before the request was liked there: the steps between two ratings don't
    count, and in doubt a like stays.
    The caller passes only changes that the user made by hand.
    """
    if not changes:
        return
    ratings = await liked_ratings(uow, user_id=user_id)
    asked: list[LikeRequest] = []
    wanted: list[tuple[UUID, str]] = []
    left: list[tuple[UUID, str]] = []
    for change in changes:
        for service, liked in ratings.items():
            like = (change.track_id, service)
            if _change_speaks_against_it(change, liked):
                asked.append((*like, change.preferred_at, change.old_state))
            elif change.new_state in liked:
                wanted.append(like)
            elif change.old_state in TURNED_DOWN:
                left.append(like)
    like_repo = uow.get_like_repository()
    await like_repo.cancel_removals(wanted, user_id=user_id)
    await like_repo.cancel_removals(left, user_id=user_id, unless_before=ratings)
    await like_repo.ask_removals(asked, user_id=user_id)
