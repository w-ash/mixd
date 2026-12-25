"""One scrobble as Last.fm reports it, and the ledger row that it becomes."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Self

from attrs import define, field

from src.domain.entities import ConnectorTrackPlay
from src.domain.entities.operations import TrackContextFields
from src.domain.entities.shared import JsonValue, empty_json_map
from src.infrastructure.connectors.lastfm.models import LastFMTrackEntry


@define(frozen=True, slots=True)
class Scrobble:
    """One play from ``user.getRecentTracks``."""

    artist_name: str
    track_name: str
    played_at: datetime
    album_name: str | None = None
    service_metadata: Mapping[str, JsonValue] = field(factory=empty_json_map)
    raw_data: Mapping[str, JsonValue] = field(factory=empty_json_map)

    @classmethod
    def from_entry(cls, entry: LastFMTrackEntry) -> Self:
        """Read one entry of the page.

        Raises:
            ValueError: If the entry has no readable time.
        """
        return cls(
            artist_name=entry.artist.name,
            track_name=entry.name,
            played_at=datetime.fromtimestamp(int(entry.timestamp_uts or ""), tz=UTC),
            album_name=entry.album.name if entry.album else None,
            service_metadata={
                TrackContextFields.LASTFM_TRACK_URL: entry.url,
                TrackContextFields.LASTFM_ARTIST_URL: entry.artist.url,
                # Neither is in the answer of getRecentTracks.
                TrackContextFields.LASTFM_ALBUM_URL: None,
                "streamable": False,
                "mbid": entry.mbid,
                "artist_mbid": entry.artist.mbid,
                "album_mbid": entry.album.mbid if entry.album else None,
                "loved": entry.loved,
            },
            raw_data={
                "track_url": entry.url,
                "artist_url": entry.artist.url,
                "album_url": None,
            },
        )

    def to_ledger_row(
        self, *, user_id: str, batch_id: str, import_timestamp: datetime
    ) -> ConnectorTrackPlay:
        """The ledger row of this scrobble. Last.fm reports no time listened."""
        return ConnectorTrackPlay(
            service="lastfm",
            user_id=user_id,
            # Last.fm has no id for a song but its names, as the user's scrobble
            # spells them.
            connector_track_identifier=f"{self.artist_name}::{self.track_name}",
            track_name=self.track_name,
            artist_name=self.artist_name,
            album_name=self.album_name,
            played_at=self.played_at,
            service_metadata=self.service_metadata,
            api_page=1,
            raw_data=self.raw_data,
            import_timestamp=import_timestamp,
            import_source="lastfm_api",
            import_batch_id=batch_id,
        )
