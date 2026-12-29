"""Apple Music payloads as the shared connector records."""

from collections.abc import Mapping
from typing import Final

from src.domain.entities import (
    ConnectorArtistCredit,
    ConnectorPlaylist,
    ConnectorTrack,
)
from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.album_facts import AlbumCover
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.matching.album_enrichment import AlbumPayload, TrackPosition
from src.domain.matching.album_resolution import stated_format
from src.infrastructure.connectors._shared.barcode import normalize_barcode
from src.infrastructure.connectors._shared.isrc import normalize_isrc
from src.infrastructure.connectors.apple.models import (
    AppleMusicAlbum,
    AppleMusicAlbumAttributes,
    AppleMusicArtists,
    AppleMusicArtwork,
    AppleMusicLibraryPlaylist,
    AppleMusicPlaylistPlayParams,
    AppleMusicSong,
)

# A thumbnail and the cover of an album's page, in pixels.
_COVER_WIDTHS: Final = (300, 640)


def _current_id(song: AppleMusicSong) -> str:
    """The id Apple considers current for this song.

    ``playParams.catalogId`` outranks the resource id when present and
    different — on library-flavored resources it carries the catalog
    identity, and on relinked catalog songs it names the successor.
    """
    play_params = song.attributes.play_params
    return (play_params.catalog_id if play_params else None) or song.id


def _apple_credits(
    name: str, artists: AppleMusicArtists | None
) -> tuple[ConnectorArtistCredit, ...]:
    """The one credit that Apple writes, with the id of the artist it names.

    Apple writes "A & B" as one name and links the two artists, or only the first.
    So an id counts only for the same name, and only if one artist has it.
    """
    if not name:
        return ()
    named = {
        artist.id
        for artist in (artists.data if artists else ())
        if artist.attributes and _is_same_name(artist.attributes.name, name)
    }
    return (
        ConnectorArtistCredit(
            credited_name=name,
            connector_artist_identifier=named.pop() if len(named) == 1 else None,
        ),
    )


def _is_same_name(one: str, other: str) -> bool:
    return " ".join(one.split()).casefold() == " ".join(other.split()).casefold()


def _album_format(attributes: AppleMusicAlbumAttributes) -> str | None:
    """What Apple calls the album. Only the title's ending tells an EP."""
    if stated := stated_format(attributes.name):
        return stated
    if attributes.is_single:
        return "single"
    if attributes.is_compilation:
        return "compilation"
    return None if attributes.is_single is None else "album"


def _covers(artwork: AppleMusicArtwork | None) -> tuple[AlbumCover, ...]:
    """The cover in the sizes that mixd shows, and never larger than Apple has it."""
    if artwork is None or not artwork.url:
        return ()
    largest = artwork.width or _COVER_WIDTHS[-1]
    return tuple(
        AlbumCover(
            artwork.url.replace("{w}", str(width)).replace("{h}", str(width)), width
        )
        for width in sorted({min(width, largest) for width in _COVER_WIDTHS})
    )


def apple_album_payload(album: AppleMusicAlbum) -> AlbumPayload:
    """An album resource as album enrichment stores it. Its videos are left out."""
    attributes = album.attributes
    return AlbumPayload(
        record=ConnectorAlbum(
            connector_name="apple",
            connector_album_identifier=album.id,
            title=attributes.name,
            artists=_apple_credits(attributes.artist_name, album.relationships.artists),
            barcode=normalize_barcode(attributes.upc),
            format=_album_format(attributes),
            release_date=attributes.release_date or None,
            covers=_covers(attributes.artwork),
            raw_metadata=attributes.model_dump(),
        ),
        positions=tuple(
            TrackPosition(track.id, track.attributes.disc_number, number)
            for track in album.relationships.tracks.data
            if track.type == "songs"
            and (number := track.attributes.track_number) is not None
        ),
    )


def apple_connector_track(song: AppleMusicSong) -> ConnectorTrack:
    """An Apple Music song as a connector track, under its current id.

    It never states the album's own artist.
    """
    attributes = song.attributes
    relationships = song.relationships
    albums = relationships.albums if relationships else None
    return ConnectorTrack(
        connector_name="apple",
        connector_track_identifier=_current_id(song),
        title=attributes.name,
        artists=_apple_credits(
            attributes.artist_name, relationships.artists if relationships else None
        ),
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


def playlist_metadata(play_params: AppleMusicPlaylistPlayParams | None) -> JsonDict:
    """What mixd keeps of a playlist for its link: the id that others can open."""
    global_id = play_params.global_id if play_params else None
    return {"global_id": global_id} if global_id else {}


def apple_playlist_url(raw_metadata: Mapping[str, JsonValue]) -> str | None:
    """The address of a playlist that has an id for others. A private one has none."""
    global_id = raw_metadata.get("global_id")
    return f"https://music.apple.com/*/playlist/{global_id}" if global_id else None


def apple_connector_playlist(playlist: AppleMusicLibraryPlaylist) -> ConnectorPlaylist:
    """A playlist of the user's library, without its songs. Apple gives no number."""
    attributes = playlist.attributes
    covers = _covers(attributes.artwork)
    return ConnectorPlaylist(
        connector_name="apple",
        connector_playlist_identifier=playlist.id,
        name=attributes.name,
        description=(attributes.description and attributes.description.standard)
        or None,
        is_public=attributes.is_public,
        can_add=attributes.can_edit,
        cover_url=covers[-1].url if covers else None,
        raw_metadata=playlist_metadata(attributes.play_params),
        tracks_known=False,
    )
