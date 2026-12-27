"""Import music data from streaming services and local database.

Functions for retrieving playlists and tracks from multiple sources:
- playlist_source: Import playlists from Spotify/LastFM or read saved playlists
- source_liked_tracks: Get user's favorited tracks with filtering and sorting
- source_played_tracks: Get listening history with time windows and sorting

All functions return standardized track data for playlist creation and analysis.
"""

from collections.abc import Mapping
from typing import cast

from src.application.services.connector_playlist_sync_service import (
    refuse_what_shows_late,
    sync_connector_playlist,
)
from src.application.services.playlist_upsert import upsert_canonical_playlist
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_reader,
)
from src.application.use_cases.create_canonical_playlist import (
    CreateCanonicalPlaylistResult,
)
from src.application.use_cases.get_liked_tracks import GetLikedTracksCommand
from src.application.use_cases.get_played_tracks import GetPlayedTracksCommand
from src.application.use_cases.get_preferred_tracks import GetPreferredTracksCommand
from src.application.use_cases.read_canonical_playlist import (
    ReadCanonicalPlaylistCommand,
    ReadCanonicalPlaylistUseCase,
)
from src.application.workflows.protocols import NodeResult, WorkflowContext
from src.config import get_logger
from src.config.constants import BusinessLimits
from src.domain.entities.playlist import ConnectorPlaylist, Playlist
from src.domain.entities.preference import PreferenceState
from src.domain.entities.shared import ConnectorPlaylistIdentifier, JsonValue
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import NotFoundError, SongsNotShownYetError
from src.domain.repositories.play import PlaySortBy
from src.domain.repositories.uow import UnitOfWorkProtocol

from .config_accessors import (
    cfg_int,
    cfg_str,
    cfg_str_or_none,
    require_canonical_playlist_uuid,
    require_connector_playlist_identifier,
)
from .execution_context import NodeContext

logger = get_logger(__name__)


def _extract_library_config(
    config: Mapping[str, JsonValue],
) -> tuple[int, str | None, str]:
    """Extract shared config for library source nodes (liked/played).

    An omitted ``limit`` means "everything", capped at
    DEFAULT_LIBRARY_QUERY_LIMIT — not a declared field default, so it lives
    here. User-specified limits pass through without clamping — the command
    validator enforces the upper bound (1M sanity guard). ``sort_by`` carries
    a declared default the executor has already applied.
    """
    limit = (
        cfg_int(config, "limit", BusinessLimits.DEFAULT_LIBRARY_QUERY_LIMIT)
        or BusinessLimits.DEFAULT_LIBRARY_QUERY_LIMIT
    )
    connector_filter = cfg_str_or_none(config, "connector_filter")
    sort_by = cfg_str(config, "sort_by")
    return limit, connector_filter, sort_by


def _build_source_tracklist(
    tracks: list[Track], playlist_name: str, source: str, source_id: str
) -> TrackList:
    """Build a TrackList with track_sources metadata from playlist result.

    Pure helper that eliminates the repeated pattern of building track source
    maps and wrapping them in a TrackList with standard metadata.
    """
    # One shared, read-only descriptor per source: every track of a playlist
    # carries the same three values, and the map travels through every
    # downstream node, so per-track copies were pure allocation.
    source_meta: dict[str, str] = {
        "playlist_name": playlist_name,
        "source": source,
        "source_id": source_id,
    }
    track_source_map = {track.id: source_meta for track in tracks}
    return TrackList(
        tracks=tracks,
        metadata={
            "track_sources": track_source_map,
            "operation": "playlist_source",
        },
    )


async def _mixds_copy(
    connector: str,
    identifier: ConnectorPlaylistIdentifier,
    uow: UnitOfWorkProtocol,
    workflow_context: WorkflowContext,
) -> Playlist | None:
    """The playlist in mixd that goes with one at a service, if there is one."""
    try:
        found = await ReadCanonicalPlaylistUseCase().execute(
            ReadCanonicalPlaylistCommand(
                user_id=workflow_context.user_id,
                playlist_id=identifier,
                connector=connector,
            ),
            uow,
        )
    except NotFoundError:
        return None
    return found.playlist


async def playlist_source(
    context: dict[str, object], config: Mapping[str, JsonValue]
) -> NodeResult:
    """Import playlist from streaming service or retrieve saved playlist.

    Fetches playlists from Spotify/LastFM and saves them locally, or reads previously
    saved playlists. When importing from services, automatically updates existing
    local copies or creates new ones.

    Args:
        context: Workflow execution context containing use cases and connectors.
        config: Configuration with required 'playlist_id' and optional 'connector'.
            If no connector specified, reads from local database.

    Returns:
        Dict containing 'tracklist': TrackList with track source metadata.

    Raises:
        ValueError: If the appropriate playlist identifier field is missing.
    """
    connector = cfg_str_or_none(config, "connector")

    ctx = NodeContext(context)
    workflow_context = ctx.extract_workflow_context()

    if not connector:
        playlist_id = require_canonical_playlist_uuid(config, node="source.playlist")
        logger.info(f"Reading canonical playlist: {playlist_id}")

        read_command = ReadCanonicalPlaylistCommand(
            user_id=workflow_context.user_id, playlist_id=playlist_id
        )
        result = await workflow_context.execute_use_case(
            workflow_context.use_cases.get_read_canonical_playlist_use_case,
            read_command,
        )

        if result.playlist is None:
            raise ValueError(f"Canonical playlist not found: {playlist_id}")

        tracklist_with_source = _build_source_tracklist(
            result.playlist.tracks,
            result.playlist.name,
            "canonical",
            playlist_id,
        )

        logger.info(
            "playlist_source complete",
            source="canonical",
            playlist_id=result.playlist.id,
            playlist_name=result.playlist.name,
            track_count=len(result.playlist.tracks),
        )
        return {"tracklist": tracklist_with_source}

    connector_playlist_identifier = require_connector_playlist_identifier(
        config, node="source.playlist", connector=connector
    )

    logger.info(f"Fetching {connector} playlist: {connector_playlist_identifier}")

    await ctx.emit_phase_progress(
        "fetch",
        "source",
        f"Fetching playlist from {connector}",
    )

    connector_ = connector  # capture narrowed str for closure

    # Deliberately no ``dry_run`` check: downstream nodes re-query tracks by
    # id from their own sessions, so previews must commit canonical rows too
    # (idempotent). See workflow_preview.py.
    async def _sync_and_upsert(uow: UnitOfWorkProtocol):
        identifier = ConnectorPlaylistIdentifier(
            resolve_playlist_reader(connector_, uow).parse_playlist_identifier(
                connector_playlist_identifier
            )
        )
        await uow.get_connector_playlist_repository().lock_for_read(
            connector_, identifier, user_id=workflow_context.user_id
        )
        connector_playlist: ConnectorPlaylist = await sync_connector_playlist(
            connector_,
            identifier,
            uow,
            user_id=workflow_context.user_id,
        )
        try:
            await refuse_what_shows_late(
                connector_playlist, uow, user_id=workflow_context.user_id
            )
        except SongsNotShownYetError as late:
            copy = await _mixds_copy(connector_, identifier, uow, workflow_context)
            if copy is not None:
                logger.warning(str(late), connector=connector_)
                await ctx.emit_phase_progress("fetch", "source", str(late))
                return copy, "kept", identifier
        if not connector_playlist.items:
            return None

        result = await upsert_canonical_playlist(
            connector_playlist,
            connector_,
            identifier,
            uow,
            metric_config=workflow_context.metric_config,
            user_id=workflow_context.user_id,
        )
        action = (
            "created"
            if isinstance(result, CreateCanonicalPlaylistResult)
            else "updated"
        )
        return result.playlist, action, identifier

    try:
        outcome = await workflow_context.execute_service(_sync_and_upsert)
    except Exception as e:
        logger.error(
            f"Source node failed: cannot fetch {connector} playlist "
            f"{connector_playlist_identifier} — stopping workflow",
            connector=connector,
            connector_playlist_identifier=connector_playlist_identifier,
            error_type=type(e).__name__,
            exc_info=True,
        )
        raise

    if outcome is None:
        logger.warning(f"Playlist empty or not found: {connector_playlist_identifier}")
        return {"tracklist": TrackList()}

    playlist, action, identifier = outcome
    tracklist_with_source = _build_source_tracklist(
        playlist.tracks,
        playlist.name,
        connector_,
        identifier,
    )

    logger.info(
        "playlist_source complete",
        action=action,
        source=connector,
        playlist_id=playlist.id,
        playlist_name=playlist.name,
        track_count=len(playlist.tracks),
    )
    return {"tracklist": tracklist_with_source}


# === User Music Library Access ===


async def source_liked_tracks(
    context: dict[str, object], config: Mapping[str, JsonValue]
) -> NodeResult:
    """Get user's favorited tracks with filtering and sorting options.

    Retrieves tracks the user has liked/favorited across music services.
    Useful for creating personal best-of playlists and analyzing music taste.

    Args:
        context: Workflow execution context.
        config: Optional parameters:
            - limit (int): Max tracks to return (default: DEFAULT_LIBRARY_QUERY_LIMIT).
            - connector_filter (str): Filter by service ("spotify", "lastfm", etc.).
            - sort_by (str): Sort method ("liked_at_desc", "liked_at_asc",
                "title_asc", "random").

    Returns:
        Dict with 'tracklist' containing favorited tracks and metadata.
    """
    limit, connector_filter, sort_by = _extract_library_config(config)

    # Get workflow context and execute use case
    ctx = NodeContext(context)
    workflow_context = ctx.extract_workflow_context()

    # Create command for use case
    command = GetLikedTracksCommand(
        user_id=workflow_context.user_id,
        limit=limit,
        connector_filter=connector_filter,
        sort_by=sort_by,
    )

    await ctx.emit_phase_progress("query", "source", "Querying liked tracks")

    # Execute business logic in use case
    result = await workflow_context.execute_use_case(
        workflow_context.use_cases.get_liked_tracks_use_case, command
    )

    if result.total_available > len(result.tracklist.tracks):
        logger.warning(
            "Source limit applied — increase 'limit' config to include all tracks",
            returned=len(result.tracklist.tracks),
            total_available=result.total_available,
        )

    logger.info(
        "source_liked_tracks complete",
        track_count=len(result.tracklist.tracks),
        connector_filter=connector_filter,
        sort_by=sort_by,
        execution_time_ms=result.execution_time_ms,
    )
    return {"tracklist": result.tracklist}


async def source_played_tracks(
    context: dict[str, object], config: Mapping[str, JsonValue]
) -> NodeResult:
    """Get user's listening history with time window and sorting options.

    Retrieves tracks the user has played across music services. Useful for
    creating discovery playlists based on recent listening or analyzing
    long-term music trends.

    Args:
        context: Workflow execution context.
        config: Optional parameters:
            - limit (int): Max tracks to return (default: DEFAULT_LIBRARY_QUERY_LIMIT).
            - days_back (int): Time window in days (e.g., 90 for last 3 months).
            - connector_filter (str): Filter by service ("spotify", "lastfm", etc.).
            - sort_by (str): Sort method ("played_at_desc", "total_plays_desc", etc.).

    Returns:
        Dict with 'tracklist' containing played tracks and metadata.
    """
    limit, connector_filter, sort_by_str = _extract_library_config(config)
    days_back = cfg_int(config, "days_back")

    # Get workflow context and execute use case
    ctx = NodeContext(context)
    workflow_context = ctx.extract_workflow_context()

    # Create command for use case
    command = GetPlayedTracksCommand(
        user_id=workflow_context.user_id,
        limit=limit,
        days_back=days_back,
        connector_filter=connector_filter,
        sort_by=cast(PlaySortBy, sort_by_str),
    )

    await ctx.emit_phase_progress("query", "source", "Querying play history")

    # Execute business logic in use case
    result = await workflow_context.execute_use_case(
        workflow_context.use_cases.get_played_tracks_use_case, command
    )

    if result.total_available > len(result.tracklist.tracks):
        logger.warning(
            "Source limit applied — increase 'limit' config to include all tracks",
            returned=len(result.tracklist.tracks),
            total_available=result.total_available,
        )

    logger.info(
        "source_played_tracks complete",
        track_count=len(result.tracklist.tracks),
        days_back=days_back,
        connector_filter=connector_filter,
        sort_by=sort_by_str,
        execution_time_ms=result.execution_time_ms,
    )
    return {"tracklist": result.tracklist}


async def source_preferred_tracks(
    context: dict[str, object], config: Mapping[str, JsonValue]
) -> NodeResult:
    """Get tracks the user has assigned a given preference state.

    Feeds workflows like "starred tracks unplayed 6 months" or "triage my hmms"
    directly from the database — no pre-load + filter roundtrip needed.

    Args:
        context: Workflow execution context.
        config: Required `state` ("hmm" | "nah" | "yah" | "star") and optional
            `limit` (int, default: DEFAULT_LIBRARY_QUERY_LIMIT).
    """
    state = cfg_str(config, "state")
    limit = cfg_int(config, "limit", BusinessLimits.DEFAULT_LIBRARY_QUERY_LIMIT)

    ctx = NodeContext(context)
    workflow_context = ctx.extract_workflow_context()

    # Command validator rejects invalid states (hmm/nah/yah/star) — raises a
    # clear ValueError before we hit the DB.
    command = GetPreferredTracksCommand(
        user_id=workflow_context.user_id,
        state=cast(PreferenceState, state),
        limit=limit,
    )

    await ctx.emit_phase_progress("query", "source", f"Querying {state} tracks")

    result = await workflow_context.execute_use_case(
        workflow_context.use_cases.get_preferred_tracks_use_case, command
    )

    returned = len(result.tracklist.tracks)
    # Proxy truncation signal: when we filled the limit, there may be more.
    # Avoids a separate COUNT query on every execution.
    if returned >= limit:
        logger.warning(
            "Source limit possibly applied — increase 'limit' config to be sure",
            returned=returned,
            limit=limit,
        )

    logger.info(
        "source_preferred_tracks complete",
        track_count=returned,
        state=state,
        execution_time_ms=result.execution_time_ms,
    )
    return {"tracklist": result.tracklist}


# Track format conversion and database operations handled by use cases
