"""Apple Music payloads as the shared connector records."""

from src.domain.entities import ConnectorArtistCredit, ConnectorTrack
from src.infrastructure.connectors._shared.isrc import normalize_isrc
from src.infrastructure.connectors.apple.models import AppleMusicSong


def _current_id(song: AppleMusicSong) -> str:
    """The id Apple considers current for this song.

    ``playParams.catalogId`` outranks the resource id when present and
    different — on library-flavored resources it carries the catalog
    identity, and on relinked catalog songs it names the successor.
    """
    play_params = song.attributes.play_params
    return (play_params.catalog_id if play_params else None) or song.id


def apple_connector_track(song: AppleMusicSong) -> ConnectorTrack:
    """An Apple Music song as a connector track, under its current id.

    A catalog song carries one ``artistName`` without an artist id (artist
    resources arrive only via ``include=artists``, which the lookup does not
    request), and never the album's own artist.
    """
    attributes = song.attributes
    relationships = song.relationships
    albums = relationships.albums if relationships else None
    return ConnectorTrack(
        connector_name="apple",
        connector_track_identifier=_current_id(song),
        title=attributes.name,
        artists=(ConnectorArtistCredit(credited_name=attributes.artist_name),)
        if attributes.artist_name
        else (),
        album=attributes.album_name or None,
        album_identifier=albums.data[0].id if albums and albums.data else None,
        disc_number=attributes.disc_number,
        track_number=attributes.track_number,
        duration_ms=attributes.duration_in_millis or None,
        isrc=normalize_isrc(attributes.isrc) if attributes.isrc else None,
        raw_metadata=song.model_dump(),
    )
