"""Track-like repository protocol.

A like is a presence row for ``(user_id, track_id, service)``. ``TrackLike`` says
what becomes of it when the user takes the like back on that service.
Every query here reads presence. ``removal_asked_at`` is the one mark on a row: the
next export takes that like back. What an export sends follows from the ratings.
"""

from collections.abc import Awaitable, Collection, Mapping, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from src.domain.entities import (
    TrackLike,
)
from src.domain.entities.preference import PreferenceState

type LikeRequest = tuple[UUID, str, datetime, PreferenceState | None]
"""A like to take back: the song, the service, when the user turned the song down, and
its rating before that. No rating also stands for one that nobody knows."""


class LikeRepositoryProtocol(Protocol):
    """Repository interface for like persistence operations."""

    def save_track_likes_batch(
        self,
        likes: list[tuple[UUID, str, datetime | None]],
        *,
        user_id: str,
    ) -> Awaitable[None]:
        """Insert or refresh like rows in bulk.

        A refreshed one is a like again: not to be taken back, nor taken back already.

        Args:
            likes: List of (track_id, service, liked_at) tuples. ``None`` says that
                nobody knows if the like is older than the song's Nah or Skip.
            user_id: Owner's user ID.
        """
        ...

    def delete_track_likes_batch(
        self,
        likes: list[tuple[UUID, str]],
        *,
        user_id: str,
    ) -> Awaitable[int]:
        """Delete like rows in bulk.

        Args:
            likes: List of (track_id, service) pairs. Pairs with no row are
                ignored.
            user_id: Owner's user ID.

        Returns:
            Number of rows deleted.
        """
        ...

    def count_liked_tracks_by_service(
        self,
        services: Sequence[str],
        *,
        user_id: str,
    ) -> Awaitable[dict[str, int]]:
        """Count likes per service in one grouped query.

        Every requested service is present in the result; one with no matching rows
        maps to 0.

        Args:
            services: Services to count likes for.
            user_id: Owner's user ID.
        """
        ...

    def get_unsynced_likes(
        self, service: str, states: Collection[PreferenceState], *, user_id: str
    ) -> Awaitable[list[UUID]]:
        """The songs with one of these ratings and no like on the service."""
        ...

    def count_likes_to_send(
        self,
        ratings: Mapping[str, Collection[PreferenceState]],
        *,
        by_id: Collection[str],
        needs_isrc: Collection[str],
        user_id: str,
    ) -> Awaitable[dict[str, int]]:
        """Count the likes that each service still lacks and can take, in one query.

        ``ratings`` has the ratings that mixd likes on each service. A service in
        ``by_id`` can't take a song that it was asked for and has no id for, nor, if
        it is in ``needs_isrc`` too, one that has neither an id there nor an ISRC. Any
        other can't take one without an artist.
        """
        ...

    def get_likes_to_take_back(
        self,
        service: str,
        states: Collection[PreferenceState],
        *,
        by_id: bool,
        user_id: str,
        track_ids: Sequence[UUID] | None = None,
    ) -> Awaitable[list[UUID]]:
        """The songs whose like the next export takes back at the service.

        ``states`` are the ratings that mixd likes there. A like is one of them if the
        user rated the song lower by hand and nothing has rated it since. With
        ``track_ids``, only these songs.
        """
        ...

    def count_likes_to_take_back(
        self,
        ratings: Mapping[str, Collection[PreferenceState]],
        *,
        by_id: Collection[str],
        user_id: str,
    ) -> Awaitable[dict[str, int]]:
        """Count what ``get_likes_to_take_back`` gives for each service, in one query."""
        ...

    def get_records(
        self, track_ids: Sequence[UUID], service: str, *, user_id: str
    ) -> Awaitable[dict[UUID, TrackLike]]:
        """What is on record for each song, also the likes that mixd took back.

        Every other read leaves those out.
        """
        ...

    def mark_taken_back(
        self, likes: Sequence[tuple[UUID, str]], *, user_id: str
    ) -> Awaitable[None]:
        """Note that mixd took these likes back by now. The rows stay."""
        ...

    def ask_removals(
        self, likes: Sequence[LikeRequest], *, user_id: str
    ) -> Awaitable[None]:
        """Mark likes, for the next export to take back. One with no row is ignored.

        A like that waits for that already gets the new date and keeps its earlier
        rating: the request goes on, until something else has rated the song.
        """
        ...

    def cancel_removals(
        self,
        likes: Sequence[tuple[UUID, str]],
        *,
        user_id: str,
        unless_before: Mapping[str, Collection[PreferenceState]] | None = None,
    ) -> Awaitable[None]:
        """Clear the marks of these likes.

        ``unless_before`` has ratings for each service: a like stays marked if the song
        had one of them before the request.
        """
        ...

    def cancel_removals_of_rated(
        self, service: str, states: Collection[PreferenceState], *, user_id: str
    ) -> Awaitable[None]:
        """Clear the marks of the songs that have one of these ratings."""
        ...
