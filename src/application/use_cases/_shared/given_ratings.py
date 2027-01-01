"""Store the ratings that new likes and playlist rules give to songs."""

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from src.domain.entities.preference import (
    PreferenceState,
    TrackPreference,
    plan_preference_changes,
)
from src.domain.entities.sourced_metadata import MetadataSource
from src.domain.repositories.uow import UnitOfWorkProtocol


async def give_ratings(
    desired: Mapping[UUID, tuple[PreferenceState | None, datetime | None]],
    rated: Mapping[UUID, TrackPreference],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    source: MetadataSource,
    undated_since: datetime | None = None,
) -> dict[UUID, TrackPreference]:
    """Store the ratings that the songs get, each with the date of its signal.

    A ``nah`` or ``skip`` that the user gave by hand since the signal stands. If a
    signal has no date, it always stands, or only if it was given since
    ``undated_since``.

    ``rated`` has the ratings of these songs, locked. No lock holds a rating that isn't
    there yet, so the user can rate a song for the first time meanwhile. That rating
    stands.

    Gives the songs whose rating is another one than in ``rated``, with that rating.
    """
    repo = uow.get_preference_repository()
    to_set, events = plan_preference_changes(
        desired,
        rated,
        user_id=user_id,
        source=source,
        undated_since=undated_since,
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
    given = {r.track_id: r for r in to_set if r.track_id not in missed}
    if not missed:
        return given
    meanwhile = await repo.get_preferences(
        list(missed), user_id=user_id, for_update=True
    )
    again = {
        song: desired[song]
        for song, rating in meanwhile.items()
        if rating.source != "manual"
    }
    given_again = await give_ratings(
        again,
        meanwhile,
        uow,
        user_id=user_id,
        source=source,
        undated_since=undated_since,
    )
    return given | meanwhile | given_again
