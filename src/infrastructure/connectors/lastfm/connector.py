"""Last.fm connector facade.

Provides the main LastFMConnector class that implements the BaseAPIConnector
protocol while delegating to modular components. The facade pattern keeps a
single public interface while the internal implementation is split across
LastFMAPIClient, LastFMOperations, and conversion utilities.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import cast, override
from urllib.parse import quote
from uuid import UUID

import attrs
from attrs import define, field

from src.config import BusinessLimits, get_logger, settings
from src.domain.entities import ConnectorTrack, Track
from src.domain.entities.connector import LikeTraits, StoredSignIn
from src.domain.entities.likes import LikeResult
from src.domain.entities.shared import JsonValue
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.connectors.base import BaseAPIConnector
from src.infrastructure.connectors.lastfm.client import LastFMAPIClient
from src.infrastructure.connectors.lastfm.conversions import (
    LastFMTrackInfo,
    convert_lastfm_track_to_connector,
)
from src.infrastructure.connectors.lastfm.error_classifier import LastFMErrorClassifier
from src.infrastructure.connectors.lastfm.models import LastFMTrackData
from src.infrastructure.connectors.lastfm.operations import LastFMOperations
from src.infrastructure.connectors.lastfm.scrobbles import Scrobble
from src.infrastructure.connectors.protocols import (
    ConnectorConfig,
    MetricSpec,
    SignInRules,
)

# Get contextual logger with service binding
logger = get_logger(__name__).bind(service="lastfm")


@define(slots=True)
class LastFMConnector(BaseAPIConnector):
    """Last.fm API connector with domain model conversion."""

    api_key: str | None = field(default=None)
    api_secret: str | None = field(default=None)
    lastfm_username: str | None = field(default=None)

    # Modular components (initialized in __attrs_post_init__)
    _client: LastFMAPIClient = field(init=False, repr=False)
    _operations: LastFMOperations = field(init=False, repr=False)

    def __attrs_post_init__(self) -> None:
        """Initialize Last.fm client and operations with provided credentials."""
        self._client = LastFMAPIClient(
            api_key=self.api_key,
            api_secret=self.api_secret,
            lastfm_username=self.lastfm_username,
        )
        self._operations = LastFMOperations(self._client)

    @property
    @override
    def connector_name(self) -> str:
        """Service identifier for this connector."""
        return "lastfm"

    @property
    @override
    def error_classifier(self):
        """Last.fm-specific error classifier."""
        return LastFMErrorClassifier()

    async def aclose(self) -> None:
        """Close underlying API client."""
        await self._client.aclose()

    # Public API Methods

    async def get_track_info(self, artist: str, title: str) -> LastFMTrackInfo:
        """Get comprehensive track information by artist and title."""
        return await self._operations.get_track_info(artist, title)

    async def get_track_info_intelligent(self, track: Track) -> LastFMTrackInfo:
        """Get track info using intelligent matching (MBID first, then artist/title)."""
        return await self._operations.get_track_info_intelligent(track)

    async def get_track_info_batch(
        self, tracks: list[Track]
    ) -> BatchAnswers[UUID, LastFMTrackInfo]:
        """Typed batch track info retrieval returning LastFMTrackInfo models."""
        return await self._operations.batch_get_track_info(tracks)

    async def get_external_track_data(
        self,
        tracks: list[Track],
        progress_callback: Callable[[int, int, str], Awaitable[None]] | None = None,
    ) -> dict[UUID, Mapping[str, JsonValue]]:
        """Unified interface for retrieving complete Last.fm track data (TrackMetadataConnector protocol).

        Uses Last.fm's batch_get_track_info to fetch complete track information objects,
        then converts to dict for protocol compliance.
        """

        typed_results = await self._operations.batch_get_track_info(
            tracks, progress_callback=progress_callback
        )
        result: dict[UUID, Mapping[str, JsonValue]] = {}
        for track_id, info in typed_results.found.items():
            raw: dict[str, JsonValue] = cast("dict[str, JsonValue]", attrs.asdict(info))
            result[track_id] = {k: v for k, v in raw.items() if v is not None}
        return result

    async def add_likes(self, songs: Sequence[Track]) -> list[LikeResult]:
        """Love every song. A like of mixd is a love on Last.fm."""
        return await self._operations.love_tracks(songs)

    @override
    def convert_track_to_connector(
        self, track_data: Mapping[str, JsonValue]
    ) -> ConnectorTrack:
        """Convert Last.fm track data to ConnectorTrack domain model.

        Validates the raw payload into a typed ``LastFMTrackData`` at this
        boundary; only the typed model flows into the conversion function.
        """
        return convert_lastfm_track_to_connector(
            LastFMTrackData.model_validate(track_data)
        )

    async def get_recent_tracks(
        self,
        username: str | None = None,
        limit: int = 200,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
    ) -> list[Scrobble]:
        """Get the scrobbles of a time span, newest first, up to ``limit``."""
        scrobbles: list[Scrobble] = []
        for entry in await self._client.get_recent_tracks(
            username, limit, from_time, to_time
        ):
            try:
                scrobbles.append(Scrobble.from_entry(entry))
            except ValueError as e:
                logger.warning(
                    f"Skipping track with invalid timestamp: "
                    f"{entry.timestamp_uts!r}, track: {entry.name!r}, error: {e}"
                )
        return scrobbles

    async def get_first_scrobble_time(self, username: str) -> datetime | None:
        """When the account's history begins. None if it has no scrobble."""
        oldest = await self._client.get_oldest_tracks(username)
        times = [int(entry.timestamp_uts) for entry in oldest if entry.timestamp_uts]
        return datetime.fromtimestamp(min(times), tz=UTC) if times else None


# Metric declarations registered by connector discovery
_METRIC_SPECS: dict[str, MetricSpec] = {
    "lastfm_user_playcount": MetricSpec(
        field="lastfm_user_playcount",
        label="Play Count (Last.fm)",
        description="Your personal play count from Last.fm scrobbles",
    ),
    "lastfm_global_playcount": MetricSpec(
        field="lastfm_global_playcount",
        label="Global Play Count (Last.fm)",
        description="Total plays across all Last.fm users",
    ),
    "lastfm_listeners": MetricSpec(
        field="lastfm_listeners",
        label="Listeners (Last.fm)",
        description="How many distinct Last.fm users have played the track",
    ),
}


def _sign_in_from_settings(user_id: str) -> StoredSignIn | None:
    """The account in the server's settings, for the local user only.

    Anyone else has to sign in: this account's plays are not theirs.
    """
    credentials = settings.credentials
    if user_id != BusinessLimits.DEFAULT_USER_ID or not (
        credentials.lastfm_key
        and credentials.lastfm_username
        and credentials.lastfm_password.get_secret_value()
    ):
        return None
    return StoredSignIn(account_name=credentials.lastfm_username)


def get_connector_config() -> ConnectorConfig:
    """Last.fm connector configuration."""
    from src.infrastructure.connectors.lastfm import factory as play_factory
    from src.infrastructure.connectors.lastfm.auth import build_auth_url
    from src.infrastructure.connectors.lastfm.matching_provider import LastFMProvider

    return {
        "factory": LastFMConnector,
        "matching_provider_factory": lambda connector: LastFMProvider(
            cast("LastFMConnector", connector)
        ),
        "metrics": _METRIC_SPECS,
        "metric_freshness_hours": settings.freshness.lastfm_hours,
        "display_name": "Last.fm",
        "category": "history",
        "auth_method": "oauth",
        "capabilities": frozenset({
            "history_import_api",
            "likes_export",
            "track_enrichment",
        }),
        # A user loves far fewer songs than they like elsewhere.
        "likes": LikeTraits(worth="star"),
        "sign_in": SignInRules(from_settings=_sign_in_from_settings),
        "build_auth_url": build_auth_url,
        "play_importer_factories": {
            "incremental": play_factory.create_play_importer,
            "full": play_factory.create_play_importer,
        },
        "import_options": frozenset({"since", "until", "force"}),
        "play_resolver_factory": play_factory.create_play_resolver,
        # Last.fm addresses artists by name — the mapping identifier *is* the
        # name — so the page path carries it URL-encoded.
        "artist_url": lambda name: f"https://www.last.fm/music/{quote(name, safe='')}",
    }
