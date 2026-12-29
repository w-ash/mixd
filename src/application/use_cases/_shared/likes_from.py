"""From which rating mixd likes a song on each service that takes likes.

The user chooses it for each service. Until then, the connector's own default holds.
"""

from collections.abc import Iterable, Mapping, Sequence

from src.application.use_cases._shared.connector_catalog import descriptors_with
from src.domain.entities.preference import (
    LikesFrom,
    PreferenceEvent,
    PreferenceState,
    states_from,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.repositories.uow import UnitOfWorkProtocol

# The key in the stored settings. It has only what the user chose.
LIKES_FROM = "likes_from"


def _defaults() -> dict[str, LikesFrom]:
    return {
        service.name: service.likes.likes_from
        for service in descriptors_with("likes_export")
        if service.likes is not None
    }


def likes_from_of(settings: Mapping[str, JsonValue]) -> dict[str, LikesFrom]:
    """The lowest rating that mixd likes, for every service that takes likes."""
    chosen = settings.get(LIKES_FROM)
    levels = _defaults()
    if isinstance(chosen, Mapping):
        for service in levels:
            match chosen.get(service):
                case "yah":
                    levels[service] = "yah"
                case "star":
                    levels[service] = "star"
                case _:
                    pass
    return levels


def with_likes_from(settings: JsonDict) -> JsonDict:
    """The settings with an entry for every service that takes likes."""
    levels: JsonDict = {**likes_from_of(settings)}
    return {**settings, LIKES_FROM: levels}


def check_services(services: Iterable[str]) -> None:
    """Refuse a service that mixd sends no likes to.

    Raises:
        ValueError: If there is one.
    """
    known = _defaults()
    if unknown := sorted(set(services) - known.keys()):
        raise ValueError(
            f"mixd sends no likes to {', '.join(unknown)}; "
            f"it sends them to: {', '.join(sorted(known))}"
        )


async def liked_ratings(
    uow: UnitOfWorkProtocol, *, user_id: str
) -> dict[str, tuple[PreferenceState, ...]]:
    """The ratings that mixd likes on each service that takes likes."""
    stored = await uow.get_user_settings_repository().load(user_id)
    return {
        service: states_from(level) for service, level in likes_from_of(stored).items()
    }


async def follow_ratings_by_hand(
    changes: Sequence[PreferenceEvent],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> None:
    """Ask for the likes back that the user's own changes speak against.

    A change from a rating that mixd likes on a service to one that it doesn't marks
    the like there. A change to a rating that it likes clears the mark. No other change
    does anything. The caller passes only changes that the user made by hand.
    """
    if not changes:
        return
    ratings = await liked_ratings(uow, user_id=user_id)
    like_repo = uow.get_like_repository()
    await like_repo.cancel_removals(
        [
            (change.track_id, service)
            for change in changes
            for service, liked in ratings.items()
            if change.new_state in liked
        ],
        user_id=user_id,
    )
    await like_repo.ask_removals(
        [
            (change.track_id, service, change.preferred_at)
            for change in changes
            for service, liked in ratings.items()
            if change.old_state in liked and change.new_state not in liked
        ],
        user_id=user_id,
    )
