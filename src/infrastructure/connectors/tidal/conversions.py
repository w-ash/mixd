"""Tidal payloads as the shared connector records.

Reads the domain-facing Tidal values (``models.py``), never the ``oas_models``
wire shapes.
"""

from src.domain.entities import ConnectorArtistCredit, ConnectorTrack
from src.infrastructure.connectors._shared.isrc import normalize_isrc
from src.infrastructure.connectors.tidal.models import TidalTrack, TidalTrackDetail

_MS_PER_SECOND = 1000


def tidal_duration_ms(track: TidalTrack) -> int | None:
    """Duration in milliseconds from the parsed seconds, or None when unknown.

    Tidal serves ISO-8601 duration strings, parsed to whole seconds at the
    ``models.py`` seam; the domain speaks milliseconds.
    """
    if not track.duration_seconds:
        return None
    return track.duration_seconds * _MS_PER_SECOND


def tidal_connector_track(detail: TidalTrackDetail) -> ConnectorTrack:
    """A fetched Tidal track as a connector track.

    Each side-loaded artist has its Tidal id where the ids line up. The album's
    artists are a relationship of the album, and the position is on its
    ``items`` relationship (``volumeNumber``, ``trackNumber``). A track document
    carries neither.
    """
    track = detail.track
    artist_ids: tuple[str | None, ...] = (
        detail.artist_ids
        if len(detail.artist_ids) == len(detail.artist_names)
        else (None,) * len(detail.artist_names)
    )
    return ConnectorTrack(
        connector_name="tidal",
        connector_track_identifier=track.id,
        title=track.title,
        artists=tuple(
            ConnectorArtistCredit(credited_name=name, connector_artist_identifier=aid)
            for name, aid in zip(detail.artist_names, artist_ids, strict=True)
        ),
        album=detail.album_title,
        album_identifier=detail.album_id,
        album_metadata={
            key: value
            for key, value in (
                ("album_type", (detail.album_type or "").lower()),
                ("release_date", detail.album_release_date),
            )
            if value
        },
        duration_ms=tidal_duration_ms(track),
        isrc=normalize_isrc(track.isrc) if track.isrc else None,
        raw_metadata={
            "title": track.title,
            "isrc": track.isrc,
            "duration_seconds": track.duration_seconds,
            "artist_names": list(detail.artist_names),
        },
    )
