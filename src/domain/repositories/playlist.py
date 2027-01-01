"""Playlist, connector-link, and assignment repository protocols.

Split from the former monolithic ``interfaces.py``.
"""

from collections.abc import Awaitable, Collection, Sequence
from datetime import datetime
from typing import Final, Literal, Protocol
from uuid import UUID

from src.domain.entities import (
    Playlist,
    PlaylistLink,
    PlaylistSyncBase,
)
from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
    PlaylistRuleSummary,
    RestoredRule,
)
from src.domain.entities.playlist_link import SyncDirection, SyncStatus
from src.domain.entities.preference import PreferenceState

type PlaylistSortBy = Literal[
    "name_asc",
    "name_desc",
    "track_count_asc",
    "track_count_desc",
    "updated_at_desc",
    "updated_at_asc",
]

DEFAULT_PLAYLIST_SORT: Final[PlaylistSortBy] = "updated_at_desc"


class PlaylistRepositoryProtocol(Protocol):
    """Repository interface for playlist persistence operations."""

    def get_playlist_by_id(
        self, playlist_id: UUID, *, user_id: str, for_update: bool = False
    ) -> Awaitable[Playlist]:
        """Get playlist by ID. Returns NotFoundError if wrong user (IDOR prevention).

        ``for_update`` waits for other edits of the playlist to end, and holds
        off new ones until the transaction ends. Use it before a save that is
        made from what was loaded.
        """
        ...

    def is_owned_by(self, playlist_id: UUID, *, user_id: str) -> Awaitable[bool]:
        """Report whether the playlist exists and belongs to the user.

        An existence probe for IDOR prevention: callers that only need to
        authorise a request check ownership here instead of hydrating the
        whole playlist. A playlist owned by another user is indistinguishable
        from one that does not exist — both return False.
        """
        ...

    def save_playlist(self, playlist: Playlist) -> Awaitable[Playlist]:
        """Save playlist."""
        ...

    def update_details(
        self,
        playlist_id: UUID,
        *,
        user_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> Awaitable[None]:
        """Write the name or the description only. None leaves a field as it is.

        Raises:
            ValueError: If ``name`` is empty.
        """
        ...

    def get_playlist_by_connector(
        self,
        connector: str,
        connector_id: str,
        *,
        user_id: str,
        raise_if_not_found: bool = True,
    ) -> Awaitable[Playlist | None]:
        """Get playlist by connector ID."""
        ...

    def update_playlist(
        self, playlist_id: UUID, playlist: Playlist, *, user_id: str
    ) -> Awaitable[Playlist]:
        """Update existing playlist, verifying ownership."""
        ...

    def delete_playlist(self, playlist_id: UUID, *, user_id: str) -> Awaitable[bool]:
        """Delete playlist by ID, verifying ownership.

        Args:
            playlist_id: Internal playlist ID to delete
            user_id: Owner's user ID for ownership verification

        Returns:
            True if playlist was deleted, False if it didn't exist
        """
        ...

    def list_all_playlists(
        self,
        *,
        user_id: str,
        query: str | None = None,
        sort_by: PlaylistSortBy = DEFAULT_PLAYLIST_SORT,
    ) -> Awaitable[list[Playlist]]:
        """List the user's playlists that match, with basic metadata.

        ``query`` keeps the playlists whose name contains it, in any case.
        Playlists that tie under ``sort_by`` are ordered by id.

        Returns playlists with minimal relationship loading for efficient
        listing operations. Suitable for CLI display and management interfaces.

        Returns:
            List of user's stored playlists with basic metadata
        """
        ...

    def get_playlists_for_track(
        self, track_id: UUID, *, user_id: str
    ) -> Awaitable[list[Playlist]]:
        """Get all playlists containing a specific track.

        Args:
            track_id: Internal track ID.

        Returns:
            List of playlists that contain the given track.
        """
        ...


class PlaylistLinkRepositoryProtocol(Protocol):
    """Repository interface for playlist link (mapping) operations."""

    def get_links_for_playlist(
        self, playlist_id: UUID
    ) -> Awaitable[list[PlaylistLink]]:
        """Get all connector links for a canonical playlist."""
        ...

    def list_by_user_connector(
        self, user_id: str, connector_name: str
    ) -> Awaitable[list[PlaylistLink]]:
        """Every playlist link for a given user on a given connector.

        Used by the Spotify browser to compute per-playlist import status
        (not-imported / imported / mapped) via set lookup against
        ``connector_playlist_identifier``.
        """
        ...

    def get_link(self, link_id: UUID) -> Awaitable[PlaylistLink | None]:
        """Get a single playlist link by ID."""
        ...

    def create_link(
        self, link: PlaylistLink, *, user_id: str
    ) -> Awaitable[PlaylistLink]:
        """Create a new playlist link under ``user_id``. Ensures the DBConnectorPlaylist exists."""
        ...

    def update_sync_status(
        self,
        link_id: UUID,
        status: SyncStatus,
        *,
        error: str | None = None,
        tracks_added: int | None = None,
        tracks_removed: int | None = None,
        tracks_unmatched: int | None = None,
    ) -> Awaitable[None]:
        """Update the sync status and optional metrics for a link."""
        ...

    def update_link_direction(
        self, link_id: UUID, direction: SyncDirection
    ) -> Awaitable[PlaylistLink | None]:
        """Update the sync direction for a link. Returns the updated link, or None if not found."""
        ...

    def delete_link(self, link_id: UUID) -> Awaitable[bool]:
        """Delete a playlist link. Returns True if deleted."""
        ...


class PlaylistSyncBaseRepositoryProtocol(Protocol):
    """Repository interface for per-link sync bases.

    The base is the external item set + snapshot id a link last reconciled to —
    the trustworthy diff base for safe sync. One base per link.
    """

    def get_for_link(self, link_id: UUID) -> Awaitable[PlaylistSyncBase | None]:
        """Return the base for a link, or None if it has never synced."""
        ...

    def upsert(self, base: PlaylistSyncBase) -> Awaitable[PlaylistSyncBase]:
        """Insert or replace the base for a link (one base per link)."""
        ...


class PlaylistAssignmentRepositoryProtocol(Protocol):
    """The user's playlist rules, and the songs that each one has handled.

    A removed rule is in no answer, unless a method says so.
    """

    def list_for_user(
        self, *, user_id: str, for_update: bool = False
    ) -> Awaitable[list[PlaylistAssignment]]:
        """All rules of a user, on every service.

        ``for_update`` keeps each of them as it is until the transaction ends.
        """
        ...

    def list_for_ids(
        self,
        assignment_ids: Sequence[UUID],
        *,
        user_id: str,
        with_removed: bool = False,
    ) -> Awaitable[list[PlaylistAssignment]]:
        """Fetch the given subset of rules in one round-trip."""
        ...

    def list_summaries(
        self, *, user_id: str, connector_playlist_ids: Collection[UUID] | None = None
    ) -> Awaitable[list[PlaylistRuleSummary]]:
        """The user's rules, each with its playlist, by service and name.

        ``connector_playlist_ids`` leaves out the rules of all other playlists.
        """
        ...

    def list_for_connector_playlist(
        self, connector_playlist_id: UUID, *, user_id: str, for_update: bool = False
    ) -> Awaitable[list[PlaylistAssignment]]:
        """All rules on one connector playlist.

        ``for_update`` lets one run at a time compare and store the handled songs.
        A rule can't be removed meanwhile. Both wait until the transaction ends.
        """
        ...

    def create_assignments(
        self, assignments: Sequence[PlaylistAssignment], *, user_id: str
    ) -> Awaitable[list[PlaylistAssignment]]:
        """Store the rules. Gives those that are new.

        A rule that is there already stays, and so does another rating rule of the
        playlist: it has one at most.
        """
        ...

    def change_rating(
        self, assignment_ids: Sequence[UUID], rating: PreferenceState, *, user_id: str
    ) -> Awaitable[None]:
        """Let these rules give another rating. They keep the songs they handled."""
        ...

    def list_songs_rated_by(
        self, assignment_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[list[UUID]]:
        """The songs that have their rating from these rules and from no other.

        A song that the user rated since isn't one, and neither is one that another
        rule has handled and gives the same rating.
        """
        ...

    def remove_assignment(
        self, assignment_id: UUID, *, user_id: str
    ) -> Awaitable[bool]:
        """Remove one rule. False if there is none."""
        ...

    def restore_assignment(
        self, assignment_id: UUID, *, user_id: str
    ) -> Awaitable[RestoredRule | None]:
        """Bring a removed rule back, with the songs that it handled.

        Its place can be taken, by the same rule made again or by another rating rule
        of the playlist. Then that one stays. None: the user has no such rule.
        """
        ...

    def get_handled_songs(
        self, assignment_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, dict[UUID, datetime]]]:
        """The songs that each rule has handled, by the rule's id.

        Each has the date when it was added to the playlist, or else when the rule
        handled it. A rule that handled none is absent.
        """
        ...

    def record_run(
        self,
        assignment_ids: Sequence[UUID],
        handled: Sequence[PlaylistAssignmentMember],
        *,
        at: datetime,
        playlist_name: str,
        user_id: str,
    ) -> Awaitable[None]:
        """Store that these rules read their playlist, its name, and what they handled."""
        ...

    def mark_unreadable(
        self, connector_playlist_id: UUID, *, at: datetime, user_id: str
    ) -> Awaitable[None]:
        """Note on the playlist's rules that the service gives no songs for it.

        The first such date stays until a run can read the playlist.
        """
        ...
