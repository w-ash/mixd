"""Last.fm business operations - Complex workflows and orchestration.

This module handles complex business logic for Last.fm operations that require
multiple API calls, batch processing, or sophisticated coordination. It uses
the LastFMAPIClient for individual API calls and integrates with shared
services for optimization.

Key components:
- LastFMOperations: High-level business workflows
- Track information retrieval with intelligent matching
- Concurrent processing for multiple track metadata requests
- User library operations (love track, get play history)

The operations layer sits between the thin API client and the connector facade,
providing reusable business logic while maintaining clean separation of concerns.
"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Final
from uuid import UUID

from attrs import define, field

from src.config import get_logger, settings
from src.domain.entities import Track
from src.domain.entities.likes import LikeResult
from src.domain.entities.track import UNKNOWN_ARTIST
from src.domain.exceptions import ConnectorActionRequiredError
from src.infrastructure.connectors._shared.fan_out import bounded_fan_out
from src.infrastructure.connectors.lastfm.client import LastFMAPIClient
from src.infrastructure.connectors.lastfm.conversions import (
    LastFMTrackInfo,
    convert_lastfm_to_domain_track,
)

# Get contextual logger for operations
logger = get_logger(__name__).bind(service="lastfm_operations")

# Concurrency ceiling for the love-track write fan-out.
_LOVE_WRITE_CONCURRENCY: Final = 5


@define(frozen=True, slots=True)
class TrackProcessingResult:
    """Result from processing a track with Last.fm metadata.

    Contains the track ID and typed LastFMTrackInfo from Last.fm API calls.
    Used to maintain type safety in batch processing operations.
    """

    track_id: UUID
    info: LastFMTrackInfo


@define(slots=True)
class LastFMOperations:
    """Business logic service for complex Last.fm operations."""

    client: LastFMAPIClient = field()

    # Track Information Retrieval

    async def get_track_info_by_mbid(self, mbid: str) -> LastFMTrackInfo:
        """Get comprehensive track information by MusicBrainz ID.

        Uses the same comprehensive parsing approach as artist/title lookups
        to maintain architectural consistency.
        """
        if not mbid:
            return LastFMTrackInfo.empty()

        try:
            result = await self.client.get_track_info_comprehensive_by_mbid(mbid)

            if result:
                return result

            logger.info(
                "Track not in Last.FM catalog",
                mbid=mbid,
                reason="not_found_in_catalog",
            )
            return LastFMTrackInfo.empty()

        except Exception as e:
            # Use error classifier to determine appropriate log level
            from src.infrastructure.connectors.lastfm.error_classifier import (
                LastFMErrorClassifier,
            )

            error_type, error_code, _error_desc = (
                LastFMErrorClassifier().classify_error(e)
            )

            if error_type == "not_found":
                # Track not found is expected behavior, not an error
                logger.info(
                    "Track not in Last.FM catalog",
                    mbid=mbid,
                    error_code=error_code,
                    reason="api_returned_not_found",
                )
            elif error_type in ("temporary", "rate_limit"):
                # Temporary errors are warnings (will be retried)
                logger.warning(
                    f"Temporary error fetching track by MBID from Last.FM: '{mbid}': {e}",
                    error=str(e),
                    error_type=type(e).__name__,
                    classified_as=error_type,
                    error_code=error_code,
                )
            else:
                # Permanent errors or unknown errors are real errors
                logger.error(
                    f"Error fetching track by MBID from Last.FM: '{mbid}': {e}",
                    error=str(e),
                    error_type=type(e).__name__,
                    classified_as=error_type,
                    error_code=error_code,
                )
            return LastFMTrackInfo.empty()

    async def get_track_info(self, artist: str, title: str) -> LastFMTrackInfo:
        """Get comprehensive track information using single optimal API call.

        Uses the comprehensive API call that gets all metadata in one request,
        avoiding multiple API calls that cause performance bottlenecks.
        """
        if not artist or not title:
            return LastFMTrackInfo.empty()

        try:
            result = await self.client.get_track_info_comprehensive(artist, title)

            if result:
                return result

            logger.info(
                "Track not in Last.FM catalog",
                artist=artist,
                title=title,
                reason="not_found_in_catalog",
            )
            return LastFMTrackInfo.empty()

        except Exception as e:
            # Use error classifier to determine appropriate log level
            from src.infrastructure.connectors.lastfm.error_classifier import (
                LastFMErrorClassifier,
            )

            error_type, error_code, _error_desc = (
                LastFMErrorClassifier().classify_error(e)
            )

            if error_type == "not_found":
                # Track not found is expected behavior, not an error
                logger.info(
                    "Track not in Last.FM catalog",
                    artist=artist,
                    title=title,
                    error_code=error_code,
                    reason="api_returned_not_found",
                )
            elif error_type in ("temporary", "rate_limit"):
                # Temporary errors are warnings (will be retried)
                logger.warning(
                    f"Temporary Last.FM error (will retry): {e}",
                    artist=artist,
                    title=title,
                    classified_as=error_type,
                    error_code=error_code,
                )
            else:
                # Permanent errors or unknown errors are real errors
                logger.error(
                    f"Last.FM error: {e}",
                    artist=artist,
                    title=title,
                    classified_as=error_type,
                    error_code=error_code,
                )
            return LastFMTrackInfo.empty()

    async def get_track_info_intelligent(self, track: Track) -> LastFMTrackInfo:
        """Get track info using intelligent matching (MBID first, then artist/title).

        Tries multiple fallback strategies:
        1. MBID lookup (if available)
        2. Artist/title lookup for each artist (multi-artist support)

        Logs each attempt for observability and debugging.
        """
        # Try MBID first if available (check lastfm or musicbrainz metadata)
        mbid = track.get_connector_attribute(
            "lastfm", "lastfm_mbid"
        ) or track.get_connector_attribute("musicbrainz", "musicbrainz_mbid")

        if mbid and isinstance(mbid, str):
            logger.debug(
                "Attempting Last.FM lookup via MBID",
                mbid=mbid,
                track_title=track.title,
                track_id=track.id,
            )
            lastfm_info = await self.get_track_info_by_mbid(mbid)
            if lastfm_info and lastfm_info.lastfm_title:
                logger.debug(
                    "Last.FM MBID lookup successful",
                    mbid=mbid,
                    found_title=lastfm_info.lastfm_title,
                    track_id=track.id,
                )
                return lastfm_info
            logger.debug(
                "Last.FM MBID lookup failed, falling back to artist/title",
                mbid=mbid,
                track_id=track.id,
            )

        # Fallback to artist/title matching - try all artists in order
        if track.artists and track.title:
            for idx, artist in enumerate(track.artists):
                artist_name = artist.credited_name
                logger.debug(
                    "Attempting Last.FM lookup via artist/title",
                    artist=artist_name,
                    title=track.title,
                    artist_index=idx,
                    total_artists=len(track.artists),
                    fallback_from_mbid=bool(mbid),
                    track_id=track.id,
                )
                result = await self.get_track_info(artist_name, track.title)
                if result and result.lastfm_title:
                    logger.debug(
                        "Last.FM artist/title lookup successful",
                        artist=artist_name,
                        artist_index=idx,
                        found_title=result.lastfm_title,
                        track_id=track.id,
                    )
                    return result
                logger.debug(
                    "Last.FM lookup failed with artist, trying next",
                    artist=artist_name,
                    artist_index=idx,
                    remaining_artists=len(track.artists) - idx - 1,
                    track_id=track.id,
                )

            # All artists failed
            logger.warning(
                "Last.FM lookup failed with all artists",
                tried_artists=[a.credited_name for a in track.artists],
                title=track.title,
                track_id=track.id,
            )
            return LastFMTrackInfo.empty()

        logger.warning(
            "Last.FM lookup failed - no MBID or artist/title available",
            track_id=track.id,
        )
        return LastFMTrackInfo.empty()

    # Batch Operations

    async def batch_get_track_info(
        self,
        tracks: list[Track],
        progress_callback: Callable[[int, int, str], Awaitable[None]] | None = None,
        **_options: object,
    ) -> dict[UUID, LastFMTrackInfo]:
        """Fetch track information for multiple tracks with bounded concurrency.

        Request pacing stays with the shared ConnectorRateLimiter inside each
        API call; this method only caps how many lookups run at once.
        """
        if not tracks:
            return {}

        logger.info(
            f"Starting LastFM batch processing for {len(tracks)} tracks",
            track_count=len(tracks),
        )

        total = len(tracks)
        completed = 0

        async def process_track(track: Track) -> TrackProcessingResult:
            nonlocal completed
            lastfm_info = await self.get_track_info_intelligent(track)
            completed += 1
            if progress_callback is not None:
                await progress_callback(
                    completed, total, f"Processed {completed}/{total}"
                )
            return TrackProcessingResult(track.id, lastfm_info)

        processed = await bounded_fan_out(
            tracks,
            process_track,
            concurrency=settings.api.lastfm.concurrency,
        )

        results: dict[UUID, LastFMTrackInfo] = {
            item.track_id: item.info for item in processed if item.info.lastfm_title
        }

        logger.info(
            "LastFM batch processing completed",
            successful_results=len(results),
            total_tracks=len(tracks),
            success_rate=f"{len(results)}/{len(tracks)}",
        )

        return results

    # User Library Operations

    async def love_tracks(self, songs: Sequence[Track]) -> list[LikeResult]:
        """Love every song by the name of its first artist and its title.

        One result for each song, in the order given. A song that fails doesn't
        stop the rest. A dead sign-in does: no song can be loved before the user
        signs in again.
        """

        async def _love(song: Track) -> LikeResult:
            artist = song.artists[0].credited_name if song.artists else UNKNOWN_ARTIST
            if artist == UNKNOWN_ARTIST:
                return LikeResult("unsendable")
            try:
                await self.client.love_track(artist, song.title)
            except ConnectorActionRequiredError:
                raise
            except Exception as exc:
                logger.warning(
                    "Failed to love track on Last.fm",
                    artist=artist,
                    title=song.title,
                    error=str(exc),
                )
                return LikeResult("failed", str(exc))
            return LikeResult("liked")

        # track.love is a write endpoint: keep bursts modest regardless of the
        # read-path concurrency setting; the client rate limiter paces the rest.
        return await bounded_fan_out(
            songs,
            _love,
            concurrency=min(settings.api.lastfm.concurrency, _LOVE_WRITE_CONCURRENCY),
            unwrap=(ConnectorActionRequiredError,),
        )

    async def enrich_track_with_lastfm_metadata(self, track: Track) -> Track:
        """Enrich a track with Last.fm metadata using FAST single API call."""
        lastfm_info = await self.get_track_info_intelligent(track)
        return convert_lastfm_to_domain_track(track, lastfm_info)
