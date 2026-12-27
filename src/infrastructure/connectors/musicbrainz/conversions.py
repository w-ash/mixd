"""MusicBrainz data conversion utilities.

This module handles all data transformations between MusicBrainz API responses
and domain models. It provides conversion functions that are stateless and can
be used independently across different parts of the MusicBrainz integration.

Key components:
- Recording data extraction from validated MusicBrainz Pydantic models
- MBID (MusicBrainz ID) extraction utilities
- ConnectorTrack construction from MusicBrainz recording data
- Release groups as the domain's album identity
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Final

from src.config import get_logger
from src.domain.entities import (
    ConnectorAlbumPlacement,
    ConnectorArtistCredit,
    ConnectorTrack,
)
from src.domain.entities.album import AlbumType
from src.domain.entities.album_facts import AlbumFacts
from src.domain.entities.shared import JsonValue
from src.domain.matching.album_enrichment import ReleaseGroup
from src.infrastructure.connectors._shared.isrc import normalize_isrc
from src.infrastructure.connectors._shared.release_date import parse_release_date
from src.infrastructure.connectors.musicbrainz.models import (
    MusicBrainzArtistCredit,
    MusicBrainzRecording,
    MusicBrainzRelease,
    MusicBrainzReleaseGroup,
)

# Get contextual logger for conversion operations
logger = get_logger(__name__).bind(service="musicbrainz_conversions")

# MusicBrainz ``primary-type`` → the domain vocabulary. Any other type
# ("Broadcast", "Other") reads as "other".
_ALBUM_TYPES: Final[Mapping[str, AlbumType]] = {
    "album": "album",
    "single": "single",
    "ep": "ep",
}
_PRECISION_BY_HYPHENS: Final = ("year", "month", "day")


def _ensure_recording(
    data: Mapping[str, JsonValue] | MusicBrainzRecording,
) -> MusicBrainzRecording:
    """Validate raw dict into a MusicBrainzRecording, or pass through if already typed."""
    if isinstance(data, MusicBrainzRecording):
        return data
    return MusicBrainzRecording.model_validate(data)


def extract_recording_metadata(
    recording_data: Mapping[str, JsonValue] | MusicBrainzRecording,
) -> dict[str, JsonValue]:
    """Extract comprehensive metadata from MusicBrainz recording data."""
    if not recording_data:
        return {}

    try:
        recording = _ensure_recording(recording_data)
    except Exception:
        return {}

    metadata: dict[str, JsonValue] = {}

    # Basic recording information
    metadata["musicbrainz_mbid"] = recording.id

    if recording.title:
        metadata["musicbrainz_title"] = recording.title

    if recording.length is not None:
        metadata["musicbrainz_duration_ms"] = recording.length

    # Artist information from first credit entry
    if recording.artist_credit:
        primary = recording.artist_credit[0]
        if primary.artist:
            metadata["musicbrainz_artist_mbid"] = primary.artist.id
            if primary.artist.name:
                metadata["musicbrainz_artist_name"] = primary.artist.name

    # Release information
    if recording.releases:
        primary_release = recording.releases[0]
        if primary_release.id:
            metadata["musicbrainz_release_mbid"] = primary_release.id
        if primary_release.title:
            metadata["musicbrainz_release_title"] = primary_release.title

    # ISRC information
    if recording.isrcs:
        metadata["musicbrainz_isrc"] = recording.isrcs[0]

    return metadata


def _artist_credits(
    artist_credit: Sequence[MusicBrainzArtistCredit],
) -> tuple[ConnectorArtistCredit, ...]:
    """The connector credits an ``artist-credit`` array states, MBIDs on board."""
    credits: list[ConnectorArtistCredit] = []
    for credit in artist_credit:
        artist = credit.artist
        name = (artist.name if artist else "") or credit.name
        if not name:
            continue
        credits.append(
            ConnectorArtistCredit(
                credited_name=name,
                connector_artist_identifier=artist.id or None if artist else None,
                join_phrase=credit.joinphrase or None,
            )
        )
    return tuple(credits)


def musicbrainz_album_placement(
    recording: MusicBrainzRecording,
) -> ConnectorAlbumPlacement:
    """The first release of a recording, as the album edition it sits on.

    The position is on the release's ``media``, which the model does not read.
    """
    release = recording.releases[0] if recording.releases else None
    return ConnectorAlbumPlacement(
        album_identifier=release.id or None if release else None,
        title=release.title or None if release else None,
        artists=_artist_credits(release.artist_credit) if release else (),
        facts=AlbumFacts(),
        disc_number=None,
        track_number=None,
    )


def _first_release_date(value: str | None) -> datetime | None:
    """A release group's date, or None when it states none or an unusable one."""
    if not value:
        return None
    try:
        return parse_release_date(value, _PRECISION_BY_HYPHENS[value.count("-")])
    except (ValueError, IndexError) as e:
        logger.warning(f"Failed to parse first release date '{value}': {e}")
        return None


def _primary_credit(artist_credit: Sequence[MusicBrainzArtistCredit]) -> str | None:
    """The first credited name as credited, else the artist's own name."""
    if not artist_credit:
        return None
    first = artist_credit[0]
    return first.name or (first.artist.name if first.artist else "") or None


def convert_release_group(
    group: MusicBrainzReleaseGroup, *, edition: MusicBrainzRelease | None = None
) -> ReleaseGroup:
    """A release group as the domain sees it.

    ``edition`` is the release that led to it. A group inside a release states
    no credit, so it takes the release's.
    """
    primary_type = group.primary_type
    return ReleaseGroup(
        mbid=group.id,
        title=group.title,
        primary_credit=_primary_credit(
            edition.artist_credit if edition else group.artist_credit
        ),
        album_type=_ALBUM_TYPES.get(primary_type.lower(), "other")
        if primary_type
        else None,
        secondary_types=frozenset(name.lower() for name in group.secondary_types),
        first_release_date=_first_release_date(group.first_release_date),
        edition_titles=(edition.title,) if edition else (),
    )


def convert_musicbrainz_track_to_connector(
    recording_data: Mapping[str, JsonValue] | MusicBrainzRecording,
) -> ConnectorTrack:
    """Convert MusicBrainz recording data to ConnectorTrack domain model.

    Args:
        recording_data: Raw recording data or validated MusicBrainzRecording

    Returns:
        ConnectorTrack with standardized fields and MusicBrainz metadata
    """
    if not recording_data:
        raise ValueError("MusicBrainz recording data is required")

    recording = _ensure_recording(recording_data)

    if not recording.id:
        raise ValueError("MusicBrainz recording must have an ID (MBID)")

    placement = musicbrainz_album_placement(recording)

    # Duration
    duration_ms = recording.length

    # ISRC from first entry
    isrc: str | None = None
    if recording.isrcs:
        isrc = normalize_isrc(recording.isrcs[0])

    # Metadata extraction
    raw_metadata = extract_recording_metadata(recording)

    return ConnectorTrack(
        connector_name="musicbrainz",
        connector_track_identifier=recording.id,
        title=recording.title,
        artists=_artist_credits(recording.artist_credit),
        album=placement.title,
        album_identifier=placement.album_identifier,
        album_artists=placement.artists,
        duration_ms=duration_ms,
        release_date=None,
        isrc=isrc,
        raw_metadata=raw_metadata,
        last_updated=datetime.now(UTC),
    )
