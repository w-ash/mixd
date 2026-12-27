"""Spotify business operations - Complex workflows and orchestration.

This module handles complex business logic for Spotify operations that require
multiple API calls, batch processing, or sophisticated coordination. It uses
the SpotifyAPIClient for individual API calls.

Key components:
- SpotifyOperations: High-level business workflows
- Playlist creation and management with batch processing
- Bulk track operations with intelligent batching
- Complex multi-step operations requiring coordination

The operations layer sits between the thin API client and the connector facade,
providing reusable business logic while maintaining clean separation of concerns.
"""

from collections.abc import Awaitable, Callable
from typing import Final

from attrs import define, field
import httpx2

from src.config import get_logger
from src.domain.entities import ConnectorPlaylist, ConnectorPlaylistItem
from src.domain.entities.likes import LikedSong, LikesPage
from src.domain.exceptions import ConnectorSyncError, ServiceUnavailableError
from src.infrastructure.connectors._shared.playlist_reads import report_page
from src.infrastructure.connectors._shared.playlist_writes import why_it_failed
from src.infrastructure.connectors.spotify.client import (
    SpotifyAPIClient,
    SpotifyTracksFetch,
)
from src.infrastructure.connectors.spotify.conversions import (
    convert_spotify_playlist_to_connector,
    convert_spotify_track_to_connector,
    extract_track_metadata_for_playlist_item,
    parse_spotify_timestamp,
    spotify_playlist_track_dump,
    validate_non_empty,
)
from src.infrastructure.connectors.spotify.models import SpotifyPlaylist

# Get contextual logger for operations
logger = get_logger(__name__).bind(service="spotify_operations")

# The most that Spotify gives in one answer.
_SAVED_TRACKS_PAGE: Final = 50


class SpotifyPaginationError(ServiceUnavailableError):
    """Raised when a paginated Spotify API call fails (suppressed error returned None)."""


@define(slots=True)
class SpotifyOperations:
    """Business logic service for complex Spotify operations.

    Handles multi-step workflows, batch processing, and coordination of
    multiple API calls.

    Example:
        >>> client = SpotifyAPIClient()
        >>> operations = SpotifyOperations(client)
        >>> playlists = await operations.fetch_all_user_playlists()
    """

    client: SpotifyAPIClient = field()

    # Bulk Track Operations

    async def get_tracks_by_ids(
        self,
        track_ids: list[str],
        progress_callback: Callable[[int, int, str], Awaitable[None]] | None = None,
    ) -> SpotifyTracksFetch:
        """Fetch multiple tracks from Spotify using the batch /tracks endpoint.

        ``tracks`` is keyed by REQUESTED ID. When Spotify redirects an old ID
        to a new one (track.id != requested_id), the entry is still keyed by
        the requested ID so callers can find their results. An id that is
        neither in ``tracks`` nor in ``unanswered`` is dead; see
        :class:`SpotifyTracksFetch` for why the two are never merged.

        progress_callback is forwarded to ``client.get_tracks_batched`` and
        invoked once per completed batch, counted in tracks.
        """
        if early_return := validate_non_empty(track_ids, SpotifyTracksFetch()):
            return early_return

        logger.info(f"Fetching {len(track_ids)} tracks in batches")

        fetch = await self.client.get_tracks_batched(
            track_ids, progress_callback=progress_callback
        )

        logger.info(
            f"Retrieved {len(fetch.tracks)}/{len(track_ids)} tracks "
            f"({len(fetch.unanswered)} unanswered)"
        )
        return fetch

    # Advanced Playlist Operations

    async def fetch_all_user_playlists(
        self, page_size: int = 50
    ) -> list[SpotifyPlaylist]:
        """Fetch every playlist visible to the current user across all pages.

        Loops GET /me/playlists with offset=0, page_size, 2*page_size, …
        until the response's `next` cursor is None. At the ~200-playlist
        scale of a typical user, this is 4 calls at page_size=50.
        """
        all_playlists: list[SpotifyPlaylist] = []
        offset = 0
        while True:
            page = await self.client.get_current_user_playlists(
                limit=page_size, offset=offset
            )
            if page is None:
                raise SpotifyPaginationError(
                    "Spotify did not return your playlists. Try again later."
                )
            all_playlists.extend(page.items)
            if page.next is None:
                break
            offset += page_size
        return all_playlists

    async def get_playlist_with_all_tracks(
        self,
        playlist_id: str,
        *,
        on_page: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> ConnectorPlaylist:
        """Fetch a Spotify playlist with all tracks using pagination.

        When ``on_page`` is provided, it is invoked once after the initial
        fetch and once per subsequent page with ``(fetched_so_far, total)``
        so callers can stream per-page progress. Callback exceptions are
        swallowed — progress emission must not break the import.

        The result has ``tracks_known`` False when Spotify returns only metadata.
        """
        # Get initial playlist data (returns validated SpotifyPlaylist)
        playlist = await self.client.get_playlist(playlist_id)
        if playlist is None:
            raise ServiceUnavailableError(
                f"Spotify did not return playlist {playlist_id}. Try again later."
            )

        # Ownership check — non-owned playlists may return empty items
        current_user_id = await self.client.get_current_user_id()
        if current_user_id and playlist.owner.id != current_user_id:
            logger.warning(
                f"Playlist '{playlist.name}' is not owned by current user — "
                "items may be unavailable under Spotify's Feb 2026 API changes",
                playlist_id=playlist_id,
                owner_id=playlist.owner.id,
                current_user_id=current_user_id,
            )

        connector_playlist = convert_spotify_playlist_to_connector(playlist)

        # Handle pagination to get all items
        items_page = playlist.items
        if items_page is None:
            return connector_playlist
        all_items = list(items_page.items)
        total_tracks = items_page.total

        await report_page(on_page, len(all_items), total_tracks)

        # Paginate until we get all items
        while items_page.next:
            next_page = await self.client.get_next_page(items_page)
            if next_page is None:
                # A short track list would read as tracks removed on Spotify.
                raise SpotifyPaginationError(
                    f"Spotify returned only {len(all_items)} of {total_tracks} "
                    f"tracks for playlist {playlist_id}"
                )
            all_items.extend(next_page.items)
            items_page = next_page
            await report_page(on_page, len(all_items), total_tracks)

        # Process each track item with its metadata
        playlist_items: list[ConnectorPlaylistItem] = []
        for idx, item in enumerate(all_items):
            if item.item is not None:
                track = item.item

                # Create ConnectorPlaylistItem with track ID and metadata
                playlist_item = ConnectorPlaylistItem(
                    connector_track_identifier=track.id,
                    position=idx,
                    added_at=item.added_at,
                    added_by_id=item.added_by.id or None,
                    extras={
                        "is_local": item.is_local,
                        **extract_track_metadata_for_playlist_item(track),
                        "added_at": item.added_at,
                        "full_track_data": spotify_playlist_track_dump(track),
                    },
                )
                playlist_items.append(playlist_item)

        # Add items to the playlist
        from attrs import evolve

        return evolve(
            connector_playlist,
            items=playlist_items,
            tracks_known=bool(playlist_items) or total_tracks == 0,
        )

    # User Library Operations

    async def read_saved_tracks(self, cursor: str | None) -> LikesPage:
        """Read one page of the user's saved tracks. The cursor is an offset.

        Raises:
            SpotifyPaginationError: If Spotify gave no answer, or one without the
                songs that it says are there.
        """
        offset = int(cursor or 0)
        logger.info(f"Fetching liked tracks from offset {offset}")
        saved_tracks = await self.client.get_saved_tracks(
            limit=_SAVED_TRACKS_PAGE, offset=offset
        )

        if saved_tracks is None:
            msg = f"Spotify API returned no response at offset {offset} (likely rate-limited or network error after retries)"
            raise SpotifyPaginationError(msg)

        total_raw = saved_tracks.get("total")
        remote_total: int | None = total_raw if isinstance(total_raw, int) else None

        items_raw = saved_tracks.get("items")
        if not isinstance(items_raw, list) or (
            not items_raw and offset < (remote_total or 0)
        ):
            msg = f"Spotify's page of liked songs at offset {offset} can't be read"
            raise SpotifyPaginationError(msg)

        songs: list[LikedSong] = []
        unreadable = empty = 0
        for item_raw in items_raw:
            item = item_raw if isinstance(item_raw, dict) else {}
            track, added_at = item.get("track"), item.get("added_at")
            if not isinstance(track, dict):
                logger.warning("An entry of the liked songs has no song", offset=offset)
                empty += 1
                continue
            liked_at = (
                parse_spotify_timestamp(added_at) if isinstance(added_at, str) else None
            )
            try:
                song = convert_spotify_track_to_connector(track)
            except ValueError as e:
                logger.warning(
                    "A liked song can't be read", offset=offset, error=str(e)
                )
                unreadable += 1
            else:
                songs.append(LikedSong(song, liked_at))

        # Determine next cursor
        next_cursor = None
        if saved_tracks.get("next") and items_raw:
            next_cursor = str(offset + len(items_raw))

        return LikesPage(
            songs,
            cursor=next_cursor,
            total=remote_total,
            unreadable=unreadable,
            empty=empty,
        )

    # Playlist Metadata Operations

    async def update_playlist_metadata(
        self, playlist_id: str, metadata_updates: dict[str, str]
    ) -> None:
        """Update Spotify playlist metadata (name, description).

        Args:
            playlist_id: Spotify playlist ID
            metadata_updates: Dictionary with 'name' and/or 'description' keys
        """
        if not metadata_updates:
            logger.debug("No metadata updates provided")
            return

        logger.info(
            f"Updating Spotify playlist {playlist_id} metadata",
            updates=metadata_updates,
        )

        # Extract supported metadata fields
        name = metadata_updates.get("name")
        description = metadata_updates.get("description")

        if name is not None or description is not None:
            try:
                await self.client.playlist_change_details(
                    playlist_id=playlist_id, name=name, description=description
                )
            except httpx2.HTTPError as error:
                raise ConnectorSyncError(
                    "spotify", f"the new name failed: {why_it_failed(error)}"
                ) from error
            logger.info(
                f"Successfully updated playlist {playlist_id} metadata",
                updates=metadata_updates,
            )
