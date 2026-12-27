"""Apple Music payloads as the shared connector records."""

from collections.abc import Mapping

from src.domain.entities import (
    ConnectorArtistCredit,
    ConnectorPlaylist,
    ConnectorTrack,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.infrastructure.connectors._shared.isrc import normalize_isrc
from src.infrastructure.connectors.apple.models import (
    AppleMusicLibraryPlaylist,
    AppleMusicSong,
)

# The width and the height of a cover, where its address leaves them open.
_COVER_SIZE = "640"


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


def apple_song_payload(song: AppleMusicSong) -> JsonDict:
    """A song as a playlist item stores it, for ``apple_song_from_payload``.

    It says on which album the song is, and where, because the import of a playlist
    has nothing else to go by. ``raw_metadata`` leaves that out.
    """
    attributes = song.attributes
    payload: JsonDict = song.model_dump()
    payload["attributes"] = attributes.model_dump() | {
        "disc_number": attributes.disc_number,
        "track_number": attributes.track_number,
    }
    if song.relationships is not None:
        payload["relationships"] = song.relationships.model_dump()
    return payload


def apple_song_from_payload(payload: Mapping[str, JsonValue]) -> ConnectorTrack:
    """The stored song of a playlist item as a connector track."""
    return apple_connector_track(AppleMusicSong.model_validate(payload))


def apple_connector_playlist(playlist: AppleMusicLibraryPlaylist) -> ConnectorPlaylist:
    """A playlist of the user's library, without its songs. Apple gives no number."""
    attributes = playlist.attributes
    cover = attributes.artwork.url if attributes.artwork else None
    return ConnectorPlaylist(
        connector_name="apple",
        connector_playlist_identifier=playlist.id,
        name=attributes.name,
        description=(attributes.description and attributes.description.standard)
        or None,
        is_public=attributes.is_public,
        can_add=attributes.can_edit,
        cover_url=cover.replace("{w}", _COVER_SIZE).replace("{h}", _COVER_SIZE)
        if cover
        else None,
        tracks_known=False,
    )
