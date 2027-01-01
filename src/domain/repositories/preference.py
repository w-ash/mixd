"""Track-preference repository protocol."""

from collections.abc import Awaitable, Collection, Sequence
from typing import Final, Literal, Protocol
from uuid import UUID

from attrs import define

from src.domain.entities.preference import (
    PreferenceEvent,
    PreferenceState,
    TrackPreference,
)
from src.domain.entities.sourced_metadata import MetadataSource

type RatedSortBy = Literal[
    "rated_at_desc", "rated_at_asc", "played_at_desc", "title_asc", "random"
]
RATED_SORTS: Final[tuple[RatedSortBy, ...]] = (
    "rated_at_desc",
    "rated_at_asc",
    "played_at_desc",
    "title_asc",
    "random",
)
DEFAULT_RATED_SORT: Final[RatedSortBy] = "rated_at_desc"


@define(frozen=True, slots=True)
class RatedTracks:
    """The tracks that have one of some ratings, in the order asked for."""

    track_ids: list[UUID]
    # How many there are without the limit.
    total: int


class PreferenceRepositoryProtocol(Protocol):
    """Repository interface for track preference persistence.

    Batch-first: single-item operations are the degenerate case of batches.
    Callers with one track pass a one-element sequence.
    """

    def get_preferences(
        self, track_ids: Sequence[UUID], *, user_id: str, for_update: bool = False
    ) -> Awaitable[dict[UUID, TrackPreference]]:
        """Get preferences for a set of tracks. Returns {track_id: preference}.

        ``for_update`` locks them in track order until the transaction ends. Use
        it before a transaction that both sets and removes preferences.
        """
        ...

    def set_preferences(
        self, preferences: Sequence[TrackPreference], *, user_id: str
    ) -> Awaitable[None]:
        """Upsert preferences. A track occurs at most once in the batch."""
        ...

    def add_first_preferences(
        self, preferences: Sequence[TrackPreference], *, user_id: str
    ) -> Awaitable[set[UUID]]:
        """Store the preferences of tracks that have none. Gives those tracks.

        No lock holds a preference that isn't there. A track that got one since the
        caller looked keeps it, and is not among the tracks given.
        """
        ...

    def remove_preferences(
        self,
        track_ids: Sequence[UUID],
        *,
        user_id: str,
        source: MetadataSource | None = None,
    ) -> Awaitable[int]:
        """Remove preferences for a set of tracks. Returns the count removed.

        When ``source`` is provided, only preferences matching that source
        are removed — used by the playlist-metadata-mapping flow to clear
        only its own contributions without touching manual preferences.
        """
        ...

    def add_events(
        self, events: Sequence[PreferenceEvent], *, user_id: str
    ) -> Awaitable[list[PreferenceEvent]]:
        """Append preference change events. Events are never updated."""
        ...

    def get_last_by_hand(
        self, track_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, PreferenceEvent]]:
        """The last change by hand of each track. A cleared rating is one too."""
        ...

    def list_by_state(
        self,
        state: PreferenceState,
        *,
        user_id: str,
        limit: int = 50,
    ) -> Awaitable[list[TrackPreference]]:
        """List preferences filtered by state, ordered by preferred_at desc."""
        ...

    def list_rated(
        self,
        states: Collection[PreferenceState],
        *,
        user_id: str,
        sort_by: RatedSortBy,
        limit: int,
    ) -> Awaitable[RatedTracks]:
        """List the tracks that have one of these ratings, up to the limit."""
        ...

    def count_by_state(self, *, user_id: str) -> Awaitable[dict[PreferenceState, int]]:
        """Count preferences grouped by state."""
        ...
