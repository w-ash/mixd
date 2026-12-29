"""Retrieves the tracks that have one of the chosen ratings, in the chosen order.

Feeds the ``source.preferred_tracks`` workflow node: "start a workflow from all my
starred tracks", or from everything that I rated Yah or Star.
"""

from attrs import define, field
from attrs.validators import and_, deep_iterable, ge, in_, instance_of, le, min_len

from src.application.utilities.timing import ExecutionTimer
from src.config.constants import BusinessLimits
from src.domain.entities.preference import PREFERENCE_STATES, PreferenceState
from src.domain.entities.track import TrackList
from src.domain.repositories.preference import (
    DEFAULT_RATED_SORT,
    RATED_SORTS,
    RatedSortBy,
)
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class GetPreferredTracksCommand:
    """Which ratings to read, in which order, and how many tracks at most."""

    user_id: str
    states: tuple[PreferenceState, ...] = field(
        validator=and_(min_len(1), deep_iterable(in_(PREFERENCE_STATES)))
    )
    limit: int = field(
        default=BusinessLimits.DEFAULT_LIBRARY_QUERY_LIMIT,
        validator=and_(instance_of(int), ge(1), le(BusinessLimits.MAX_USER_LIMIT)),
    )
    sort_by: RatedSortBy = field(default=DEFAULT_RATED_SORT, validator=in_(RATED_SORTS))


@define(frozen=True, slots=True)
class GetPreferredTracksResult:
    """The tracks, and how many there are without the limit."""

    tracklist: TrackList
    total_available: int
    execution_time_ms: int = 0


@define(slots=True)
class GetPreferredTracksUseCase:
    """Reads the rated tracks for a workflow source, or for the assistant."""

    async def execute(
        self, command: GetPreferredTracksCommand, uow: UnitOfWorkProtocol
    ) -> GetPreferredTracksResult:
        timer = ExecutionTimer()
        async with uow:
            rated = await uow.get_preference_repository().list_rated(
                command.states,
                user_id=command.user_id,
                sort_by=command.sort_by,
                limit=command.limit,
            )
            tracks = await uow.get_track_repository().find_tracks_by_ids(
                rated.track_ids
            )

        return GetPreferredTracksResult(
            tracklist=TrackList(
                tracks=[tracks[song] for song in rated.track_ids if song in tracks],
                metadata={"operation": "get_preferred_tracks"},
            ),
            total_available=rated.total,
            execution_time_ms=timer.stop(),
        )
