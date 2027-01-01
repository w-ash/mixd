"""What a like means on each service: Yah or Star.

One choice of the user for each service, in both directions: a new like gives at least
that rating, and mixd likes the songs from that rating up. Until the user chooses, the
connector's own default holds.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Final
from uuid import UUID

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.domain.entities.connector import Capability
from src.domain.entities.preference import (
    TURNED_DOWN,
    LikeMeans,
    PreferenceEvent,
    PreferenceState,
    states_from,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.repositories.uow import UnitOfWorkProtocol

# The key in the stored settings. It has only what the user chose.
LIKE_MEANS: Final = "like_means"

_OF_LIKES: Final[frozenset[Capability]] = frozenset({
    "likes_import",
    "likes_export",
    "likes_check",
})


def _defaults() -> dict[str, LikeMeans]:
    return {
        service.name: service.likes.means
        for service in default_connector_catalog().list_descriptors()
        if service.likes is not None and _OF_LIKES & service.capabilities
    }


def like_means_of(settings: Mapping[str, JsonValue]) -> dict[str, LikeMeans]:
    """What a like means, for every service that mixd reads likes from or sends to."""
    chosen = settings.get(LIKE_MEANS)
    means = _defaults()
    if isinstance(chosen, Mapping):
        for service in means:
            match chosen.get(service):
                case "yah":
                    means[service] = "yah"
                case "star":
                    means[service] = "star"
                case _:
                    pass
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


async def follow_ratings_by_hand(
    changes: Sequence[PreferenceEvent],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> None:
    """Ask for the likes back that the user's own changes speak against.

    A change to Nah or Skip marks the like on every service. So does a change from a
    rating that mixd likes on a service to one that it doesn't, on that service. A
    change to a rating that it likes clears the mark, and so does one that leaves Nah
    and Skip: nobody can say then what the user wants there, and in doubt a like stays.
    The caller passes only changes that the user made by hand.
    """
    if not changes:
        return
    ratings = await liked_ratings(uow, user_id=user_id)
    like_repo = uow.get_like_repository()
    asked: list[tuple[UUID, str, datetime]] = []
    cancelled: list[tuple[UUID, str]] = []
    for change in changes:
        for service, liked in ratings.items():
            if change.new_state in TURNED_DOWN or (
                change.old_state in liked and change.new_state not in liked
            ):
                asked.append((change.track_id, service, change.preferred_at))
            elif change.new_state in liked or change.old_state in TURNED_DOWN:
                cancelled.append((change.track_id, service))
    await like_repo.cancel_removals(cancelled, user_id=user_id)
    await like_repo.ask_removals(asked, user_id=user_id)
