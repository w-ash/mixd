"""Spotify connector facade.

Provides the main SpotifyConnector class that implements the BaseAPIConnector
protocol while delegating to modular components. The facade pattern keeps a
single public interface while the internal implementation is split across
SpotifyAPIClient, SpotifyOperations, and conversion utilities.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
import re
from typing import cast, override
from uuid import UUID

from attrs import define, evolve, field

from src.config import get_logger, settings
from src.config.constants import SpotifyConstants
from src.domain.entities import (
    ConnectorPlaylist,
    ConnectorTrack,
    Playlist,
    Track,
)
from src.domain.entities.album_facts import AlbumFacts
from src.domain.entities.connector import LikeTraits, PlayPolling
from src.domain.entities.likes import LikesPage
from src.domain.entities.shared import JsonValue
from src.domain.matching.album_enrichment import AlbumPayload
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.playlist.diff_engine import PlaylistOperation, PlaylistOpsOutcome
from src.domain.repositories.track import TrackRepositoryProtocol
from src.infrastructure.connectors.base import BaseAPIConnector
from src.infrastructure.connectors.protocols import (
    ConnectorConfig,
    MetricSpec,
    SignInRules,
)
from src.infrastructure.connectors.spotify.auth import (
    CAPABILITY_SCOPES,
    SIGN_IN_LIFETIME,
)
from src.infrastructure.connectors.spotify.client import (
    RECENTLY_PLAYED_PAGE_LIMIT,
    SpotifyAPIClient,
    SpotifyTracksFetch,
)
from src.infrastructure.connectors.spotify.conversions import (
    convert_spotify_playlist_to_connector,
    convert_spotify_track_to_connector,
    spotify_album_payload,
)
from src.infrastructure.connectors.spotify.error_classifier import (
    SpotifyErrorClassifier,
)
from src.infrastructure.connectors.spotify.models import SpotifyTrack
from src.infrastructure.connectors.spotify.operations import (
    AppendTracksResult,
    SpotifyOperations,
    SpotifyPlaylistDetails,
)
from src.infrastructure.connectors.spotify.playlist_identifiers import (
    parse_spotify_playlist_id,
)
from src.infrastructure.connectors.spotify.playlist_sync_operations import (
    SpotifyPlaylistSyncOperations,
)

# Track conversion registry removed - conversions handled directly in modules

_TRACK_ID = re.compile(r"[0-9A-Za-z]{22}")

# Get contextual logger with service binding
logger = get_logger(__name__).bind(service="spotify")


@define(slots=True)
class SpotifyConnector(BaseAPIConnector):
    """Spotify connector facade with modular architecture.

    Maintains backward compatibility by implementing the same public interface
    as the original SpotifyConnector while delegating to focused modular
    components for improved maintainability and testability.

    Components:
    - SpotifyAPIClient: Pure API wrapper for individual Spotify API calls
    - SpotifyOperations: Business logic for complex workflows and batch processing
    - SpotifyPlaylistSyncOperations: Differential playlist synchronization
    - Conversion utilities: Data transformation between Spotify and domain models

    All public methods preserve exact same signatures and behavior for
    backward compatibility across the codebase.
    """

    # Internal components (not exposed publicly)
    _client: SpotifyAPIClient = field(init=False, repr=False)
    _operations: SpotifyOperations = field(init=False, repr=False)
    _sync_ops: SpotifyPlaylistSyncOperations = field(init=False, repr=False)

    @property
    @override
    def connector_name(self) -> str:
        """The name of this connector."""
        return "spotify"

    @property
    @override
    def error_classifier(self):
        """Spotify-specific error classifier."""
        return SpotifyErrorClassifier()

    @property
    def client(self):
        """Access to underlying Spotify client for compatibility."""
        return self._client

    def __attrs_post_init__(self) -> None:
        """Initialize modular components."""
        logger.debug("Initializing modular Spotify connector")

        # Initialize client and operations
        self._client = SpotifyAPIClient()
        self._operations = SpotifyOperations(self._client)
        self._sync_ops = SpotifyPlaylistSyncOperations(self._client)

    async def aclose(self) -> None:
        """Close underlying API client."""
        await self._client.aclose()

    # Track Operations - Delegate to operations

    async def get_external_track_data(
        self,
        tracks: list[Track],
        progress_callback: Callable[[int, int, str], Awaitable[None]] | None = None,
    ) -> dict[UUID, Mapping[str, JsonValue]]:
        """Unified interface for retrieving complete Spotify track data (TrackMetadataConnector protocol).

        Extracts Spotify IDs from Track objects and returns complete Spotify track objects
        keyed by track.id. This standardizes the interface across all connectors.

        Forwards progress_callback to ``_operations.get_tracks_by_ids`` so
        per-track progress fires as concurrent Spotify requests resolve.
        """
        # Extract Spotify IDs from tracks that have them
        spotify_mapped = [
            (track, track.connector_track_identifiers.get("spotify"))
            for track in tracks
            if track.connector_track_identifiers.get("spotify")
        ]

        if not spotify_mapped:
            return {}

        # Get spotify IDs and call existing bulk method
        spotify_ids = [sid for _, sid in spotify_mapped if sid is not None]
        raw_metadata = (
            await self._operations.get_tracks_by_ids(
                spotify_ids, progress_callback=progress_callback
            )
        ).tracks

        # Map back to track.id format expected by the protocol
        return {
            track.id: cast(dict[str, JsonValue], raw_metadata[spotify_id].model_dump())
            for track, spotify_id in spotify_mapped
            if spotify_id in raw_metadata
        }

    async def get_tracks_by_ids(self, track_ids: list[str]) -> SpotifyTracksFetch:
        """Fetch multiple tracks from Spotify in bulk.

        Answered tracks and the ids whose request never landed come back
        separately — see :class:`SpotifyTracksFetch`.
        """
        return await self._operations.get_tracks_by_ids(track_ids)

    async def get_track_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, ConnectorTrack]:
        """Read tracks, 50 ids a request, under the ids they were asked for by.

        One malformed id fails its whole request, so Spotify is not asked.
        """
        asked = [
            identifier for identifier in identifiers if _TRACK_ID.fullmatch(identifier)
        ]
        fetch = await self.get_tracks_by_ids(asked)
        found = {
            identifier: _under_requested_id(track, identifier)
            for identifier, track in fetch.tracks.items()
            if track.name
        }
        untitled = fetch.tracks.keys() - found.keys()
        return BatchAnswers(
            found=found,
            unanswered=fetch.unanswered,
            unusable=frozenset(untitled | (set(identifiers) - set(asked))),
        )

    async def get_album_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, AlbumPayload]:
        """Read full album objects, 20 ids a request."""
        fetch = await self._client.get_albums_batched(identifiers)
        return BatchAnswers(
            found={
                identifier: spotify_album_payload(identifier, album)
                for identifier, album in fetch.found.items()
                if album.name
            },
            unanswered=fetch.unanswered,
        )

    async def search_by_isrc(self, isrc: str) -> SpotifyTrack | None:
        """Search for a track using ISRC identifier."""
        return await self._client.search_by_isrc(isrc)

    async def search_track(
        self, query: str, limit: int = SpotifyConstants.SEARCH_DEFAULT_LIMIT
    ) -> list[SpotifyTrack]:
        """Send a prepared search query to Spotify and return the candidates.

        Returns multiple candidates so callers can rank by similarity. The
        query is built by the caller (see ``client.field_filtered_search_query``
        and ``client.free_text_search_query``) and sent verbatim.
        """
        return await self._client.search_track(query, limit)

    # Playlist Operations - Delegate to operations

    async def create_playlist(
        self,
        name: str,
        tracks: list[Track],
        description: str | None = None,
    ) -> str:
        """Create a new Spotify playlist with tracks."""
        return await self._operations.create_playlist_with_tracks(
            name, tracks, description
        )

    async def update_playlist(
        self,
        playlist_id: str,
        playlist: Playlist,
        replace: bool = True,
    ) -> None:
        """Update an existing Spotify playlist."""
        await self._operations.update_playlist_content(playlist_id, playlist, replace)

    async def execute_playlist_operations(
        self,
        playlist_id: str,
        operations: list[PlaylistOperation],
        snapshot_id: str | None = None,
        track_repo: TrackRepositoryProtocol | None = None,
    ) -> PlaylistOpsOutcome:
        """Execute a list of differential playlist operations."""
        return await self._sync_ops.execute_playlist_operations(
            playlist_id, operations, snapshot_id, track_repo
        )

    # User Library Operations - Delegate to client/operations

    async def check_likes(self, songs: Sequence[Track]) -> dict[UUID, bool]:
        """Whether each song is saved in the user's library, by the song's own id.

        A song without a Spotify id is left out, and so is one whose request failed.
        """
        uris = {
            song.id: f"spotify:track:{spotify_id}"
            for song in songs
            if (spotify_id := song.connector_track_identifiers.get("spotify"))
        }
        saved = await self._client.check_library_contains(
            list(dict.fromkeys(uris.values()))
        )
        return {song: saved[uri] for song, uri in uris.items() if uri in saved}

    async def get_likes(self, cursor: str | None = None) -> LikesPage:
        """Read one page of the user's saved tracks, the latest first."""
        return await self._operations.read_saved_tracks(cursor)

    # Additional Playlist Operations - Delegate to operations

    async def append_tracks_to_playlist(
        self, playlist_id: str, tracks: list[Track]
    ) -> AppendTracksResult:
        """Append tracks to an existing Spotify playlist."""
        return await self._operations.append_tracks_to_playlist(playlist_id, tracks)

    async def update_playlist_metadata(
        self, playlist_id: str, metadata_updates: dict[str, str]
    ) -> None:
        """Update Spotify playlist metadata (name, description)."""
        await self._operations.update_playlist_metadata(playlist_id, metadata_updates)

    async def get_playlist_details(self, playlist_id: str) -> SpotifyPlaylistDetails:
        """Get basic Spotify playlist metadata."""
        return await self._operations.get_playlist_details(playlist_id)

    @override
    async def get_playlist(
        self,
        playlist_id: str,
        *,
        on_page: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> ConnectorPlaylist:
        """Fetch one playlist with all items (paginated until exhausted).

        Concrete override of the base-class ``get_playlist`` (which raises
        ``NotImplementedError``), keeping the typed ``PlaylistConnector``
        protocol satisfied. Forwards ``on_page`` to the pagination loop so
        long fetches surface per-page progress.
        """
        return await self._operations.get_playlist_with_all_tracks(
            playlist_id, on_page=on_page
        )

    @override
    def parse_playlist_identifier(self, raw_input: str) -> str:
        """Normalize a Spotify playlist URL, URI, or raw ID to the raw ID."""
        return parse_spotify_playlist_id(raw_input)

    async def fetch_user_playlists(self) -> list[ConnectorPlaylist]:
        """List every playlist the authenticated user owns or follows.

        Metadata-only: per-playlist items are a ``{href, total}`` summary,
        not a full tracks list. Callers that need tracks must follow up
        with ``get_playlist`` or ``get_playlist_with_all_tracks`` per ID.
        """
        spotify_playlists = await self._operations.fetch_all_user_playlists()
        return [convert_spotify_playlist_to_connector(p) for p in spotify_playlists]

    @override
    def convert_track_to_connector(
        self, track_data: Mapping[str, JsonValue]
    ) -> ConnectorTrack:
        """Convert Spotify track data to ConnectorTrack domain model."""
        return convert_spotify_track_to_connector(track_data)


# Metric declarations registered by connector discovery
_METRIC_SPECS: dict[str, MetricSpec] = {
    "explicit_flag": MetricSpec(
        field="explicit",
        label="Explicit Flag",
        description="Whether the track has explicit content (from Spotify)",
    ),
}


def _under_requested_id(track: SpotifyTrack, requested_id: str) -> ConnectorTrack:
    """The track's payload, stored under the id that it was asked for by.

    The payload describes the current id: a requested id that Spotify now has
    under another one names no album.
    """
    payload = convert_spotify_track_to_connector(track)
    if track.id == requested_id:
        return payload
    return evolve(
        payload,
        connector_track_identifier=requested_id,
        album=None,
        album_identifier=None,
        disc_number=None,
        track_number=None,
        album_artists=(),
        album_facts=AlbumFacts(),
    )


def get_connector_config() -> ConnectorConfig:
    """Spotify connector configuration."""
    from src.infrastructure.connectors.spotify import factory as play_factory
    from src.infrastructure.connectors.spotify.auth import build_auth_url
    from src.infrastructure.connectors.spotify.matching_provider import SpotifyProvider
    from src.infrastructure.connectors.spotify.status import refresh_sign_in

    return {
        "factory": SpotifyConnector,
        "matching_provider_factory": lambda connector: SpotifyProvider(
            cast("SpotifyConnector", connector)
        ),
        "metrics": _METRIC_SPECS,
        "metric_freshness_hours": settings.freshness.spotify_hours,
        "display_name": "Spotify",
        "category": "streaming",
        "auth_method": "oauth",
        "capabilities": frozenset({
            "playlist_import",
            "playlist_sync",
            "likes_import",
            "history_import_file",
            "history_import_api",
            "track_enrichment",
            "likes_check",
            "album_lookup",
            "song_lookup",
        }),
        "capability_notes": {
            "history_import_api": (
                "Spotify keeps only your 50 latest plays, so sync often. Older"
                " plays come from Last.fm or from a data export, and the same"
                " play is never counted twice."
            ),
        },
        "likes": LikeTraits(worth="yah", newest_first=True),
        "sign_in": SignInRules(
            scopes=CAPABILITY_SCOPES,
            lifetime=SIGN_IN_LIFETIME,
            refresh=refresh_sign_in,
        ),
        "build_auth_url": build_auth_url,
        "play_importer_factories": {
            "incremental": play_factory.create_recently_played_importer,
            "file": play_factory.create_play_importer,
        },
        "import_options": frozenset({"limit", "force"}),
        "play_resolver_factory": play_factory.create_play_resolver,
        "cross_discovery_factory": play_factory.create_cross_discovery_provider,
        "play_polling": PlayPolling(window=RECENTLY_PLAYED_PAGE_LIMIT, dated=True),
        "track_url": lambda track_id: f"https://open.spotify.com/track/{track_id}",
        "artist_url": lambda artist_id: f"https://open.spotify.com/artist/{artist_id}",
        "artist_address": lambda artist_id: (
            f"https://open.spotify.com/artist/{artist_id}"
        ),
        "album_url": lambda album: (
            f"https://open.spotify.com/album/{album.connector_album_identifier}"
        ),
        "playlist_url": lambda playlist_id: (
            f"https://open.spotify.com/playlist/{playlist_id}"
        ),
    }
