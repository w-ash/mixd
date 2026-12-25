"""Core domain entities representing music concepts."""

from .album import (
    ALBUM_TYPES,
    Album,
    AlbumMapping,
    AlbumType,
    ConnectorAlbum,
    ConnectorAlbumPlacement,
    album_placement,
    is_album_type,
)
from .artist import (
    ARTIST_KINDS,
    VARIOUS_ARTISTS_SENTINELS,
    Artist,
    ArtistAlias,
    ArtistFavorite,
    ArtistKind,
    ArtistMapping,
    ConnectorArtist,
    is_artist_kind,
    is_various_artists,
)
from .connector import (
    Capability,
    ConnectorAuthError,
    ConnectorAuthMethod,
    ConnectorCategory,
    ConnectorStatus,
    ConnectorStatusState,
    derive_status_state,
)

# Track-related entities
# Operation-related entities
# Integrity monitoring
from .integrity import CheckStatus, IntegrityCheckResult, IntegrityReport
from .operations import (
    PLAY_EXCLUSION_REASONS,
    ConnectorTrackPlay,
    OperationResult,
    PlayExclusionReason,
    PlayRecord,
    PlaySource,
    PollHealth,
    SyncCheckpoint,
    SyncCheckpointStatus,
    TrackPlay,
    create_lastfm_play_record,
)

# Playlist-related entities
from .playlist import (
    DB_PSEUDO_CONNECTOR,
    ConnectorPlaylist,
    ConnectorPlaylistItem,
    ConnectorTrackRef,
    Playlist,
    PlaylistEntry,
)
from .playlist_link import PlaylistLink, SyncDirection, SyncStatus
from .playlist_sync_base import PlaylistSyncBase

# Preference entities
from .preference import (
    PREFERENCE_ORDER,
    PreferenceEvent,
    PreferenceState,
    TrackPreference,
)

# Schedule entities
from .schedule import (
    Schedule,
    ScheduleStatus,
    ScheduleTargetType,
    ScheduleType,
)

# Shared utilities
from .shared import MetricValue, ensure_utc, utc_now_factory

# Sourced metadata (shared by preferences, tags, playlist metadata)
from .sourced_metadata import SOURCE_PRIORITY, MetadataSource, should_override

# Summary metrics
from .summary_metrics import SummaryMetric, SummaryMetricCollection

# Tag entities
from .tag import (
    MAX_TAG_LENGTH,
    TagAction,
    TagEvent,
    TrackTag,
    normalize_tag,
    parse_tag,
)
from .track import (
    ArtistCredit,
    ConnectorArtistCredit,
    ConnectorTrack,
    MetadataKey,
    Track,
    TrackLike,
    TrackList,
    TrackListMetadata,
    TrackMetric,
    canonical_from_connector_track,
    credits_display,
)

# Track mapping entity
from .track_mapping import TrackMapping

# Workflow definition entities
from .workflow import WorkflowDef, WorkflowTaskDef

__all__ = [
    "ALBUM_TYPES",
    "ARTIST_KINDS",
    "DB_PSEUDO_CONNECTOR",
    "MAX_TAG_LENGTH",
    "PLAY_EXCLUSION_REASONS",
    "PREFERENCE_ORDER",
    "SOURCE_PRIORITY",
    "VARIOUS_ARTISTS_SENTINELS",
    "Album",
    "AlbumMapping",
    "AlbumType",
    "Artist",
    "ArtistAlias",
    "ArtistCredit",
    "ArtistFavorite",
    "ArtistKind",
    "ArtistMapping",
    "Capability",
    "CheckStatus",
    "ConnectorAlbum",
    "ConnectorAlbumPlacement",
    "ConnectorArtist",
    "ConnectorArtistCredit",
    "ConnectorAuthError",
    "ConnectorAuthMethod",
    "ConnectorCategory",
    "ConnectorPlaylist",
    "ConnectorPlaylistItem",
    "ConnectorStatus",
    "ConnectorStatusState",
    "ConnectorTrack",
    "ConnectorTrackPlay",
    "ConnectorTrackRef",
    "IntegrityCheckResult",
    "IntegrityReport",
    "MetadataKey",
    "MetadataSource",
    "MetricValue",
    "OperationResult",
    "PlayExclusionReason",
    "PlayRecord",
    "PlaySource",
    "Playlist",
    "PlaylistEntry",
    "PlaylistLink",
    "PlaylistSyncBase",
    "PollHealth",
    "PreferenceEvent",
    "PreferenceState",
    "Schedule",
    "ScheduleStatus",
    "ScheduleTargetType",
    "ScheduleType",
    "SummaryMetric",
    "SummaryMetricCollection",
    "SyncCheckpoint",
    "SyncCheckpointStatus",
    "SyncDirection",
    "SyncStatus",
    "TagAction",
    "TagEvent",
    "Track",
    "TrackLike",
    "TrackList",
    "TrackListMetadata",
    "TrackMapping",
    "TrackMetric",
    "TrackPlay",
    "TrackPreference",
    "TrackTag",
    "WorkflowDef",
    "WorkflowTaskDef",
    "album_placement",
    "canonical_from_connector_track",
    "create_lastfm_play_record",
    "credits_display",
    "derive_status_state",
    "ensure_utc",
    "is_album_type",
    "is_artist_kind",
    "is_various_artists",
    "normalize_tag",
    "parse_tag",
    "should_override",
    "utc_now_factory",
]
