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


class LikeRepositoryProtocol(Protocol):
    """Repository interface for like persistence operations."""

    def get_track_likes(
        self, track_id: UUID, *, user_id: str, services: list[str] | None = None
    ) -> Awaitable[list[TrackLike]]:
        """Get likes for a track across services."""
        ...

    def save_track_likes_batch(
        self,
        likes: list[tuple[UUID, str, datetime | None]],
        *,
        user_id: str,
    ) -> Awaitable[list[TrackLike]]:
        """Insert or refresh like rows in bulk. A refreshed one is not to be removed.

        Args:
            likes: List of (track_id, service, liked_at) tuples. A ``None``
                ``liked_at`` is stamped with the current time.
            user_id: Owner's user ID.

        Returns:
            List of saved TrackLike domain objects.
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

    def get_likes(
        self, track_ids: Sequence[UUID], services: Sequence[str], *, user_id: str
    ) -> Awaitable[list[TrackLike]]:
        """The likes of these songs on the given services, with their dates."""
        ...

    def get_liked_status_batch(
        self,
        track_ids: list[UUID],
        services: list[str] | None = None,
        *,
        user_id: str,
    ) -> Awaitable[dict[UUID, set[str]]]:
        """Find which services each track is liked on: any, or the given ones.

        Returns:
            Mapping of track_id → set of services with a like row. A track
            with no like on any requested service is absent.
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
    ) -> Awaitable[dict[UUID, datetime]]:
        """The songs with one of these ratings and no like on the service.

        Gives when the user formed each opinion, which is the date of its like.
        """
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

    def get_asked_removals(
        self, track_ids: Sequence[UUID], service: str, *, user_id: str
    ) -> Awaitable[dict[UUID, datetime]]:
        """When the user turned each song down whose like is still on record."""
        ...

    def ask_removals(
        self, likes: Sequence[tuple[UUID, str, datetime]], *, user_id: str
    ) -> Awaitable[None]:
        """Mark (track_id, service) pairs, for the next export to take back.

        The date says when the user turned the song down. Pairs with no row are ignored.
        """
        ...

    def cancel_removals(
        self, likes: Sequence[tuple[UUID, str]], *, user_id: str
    ) -> Awaitable[None]:
        """Clear the marks of these likes."""
        ...

    def cancel_removals_of_rated(
        self, service: str, states: Collection[PreferenceState], *, user_id: str
    ) -> Awaitable[None]:
        """Clear the marks of the songs that have one of these ratings."""
        ...
