"""Spotify data conversion utilities.

This module handles all data transformations between Spotify API responses
and domain models. It provides conversion functions and helper utilities that
are used across the Spotify connector architecture.

Key components:
- Track conversion: Spotify API track data → ConnectorTrack domain models
- Playlist conversion: Spotify API playlist data → ConnectorPlaylist domain models
- Helper utilities: URI extraction, validation, data processing

The conversion functions are stateless and can be used independently across
different parts of the Spotify integration.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final

from src.config import get_logger
from src.domain.entities import (
    ConnectorArtistCredit,
    ConnectorPlaylist,
    ConnectorTrack,
)
from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.album_facts import AlbumCover, AlbumFacts
from src.domain.entities.playback import Playback, PlaybackAction, PlayingItem
from src.domain.entities.shared import JsonDict, JsonValue, json_int, json_str
from src.domain.matching.album_enrichment import AlbumPayload, TrackPosition
from src.infrastructure.connectors._shared.barcode import normalize_barcode
from src.infrastructure.connectors._shared.isrc import normalize_isrc
from src.infrastructure.connectors._shared.release_date import parse_release_date
from src.infrastructure.connectors.spotify.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyCurrentlyPlaying,
    SpotifyFullAlbum,
    SpotifyImages,
    SpotifyPlayingItem,
    SpotifyPlaylist,
    SpotifyTrack,
)

# Get contextual logger for conversion operations
logger = get_logger(__name__).bind(service="spotify_conversions")


def spotify_artist_credits(
    artists: Iterable[SpotifyArtist],
) -> tuple[ConnectorArtistCredit, ...]:
    """The connector credits a Spotify ``artists`` list states, ids on board.

    Every Spotify conversion builds its credits here so the artist id lands
    on the credit itself, never beside it. An artist without a name is no credit.
    """
    return tuple(
        ConnectorArtistCredit(
            credited_name=a.name, connector_artist_identifier=a.id or None
        )
        for a in artists
        if a.name
    )


def spotify_album_dump(album: SpotifyAlbum) -> JsonDict:
    """What the payload states about an album, cover art included.

    A full album's track list stays out: it is stored as track positions.
    """
    dump: JsonDict = album.model_dump(exclude_unset=True, exclude={"tracks"})
    if album.images:
        dump["images"] = [dict(image) for image in album.images]
    return dump


def _album_facts(album: SpotifyAlbum) -> AlbumFacts:
    return AlbumFacts(
        format=(album.album_type or "").lower() or None,
        release_date=album.release_date or None,
        covers=tuple(
            AlbumCover(url, json_int(image.get("width")) or None)
            for image in album.images
            if (url := json_str(image.get("url")))
        ),
    )


def spotify_album_payload(identifier: str, album: SpotifyFullAlbum) -> AlbumPayload:
    """A full album object as album enrichment stores it.

    ``identifier`` is the id the album was asked for by.
    """
    facts = _album_facts(album)
    return AlbumPayload(
        record=ConnectorAlbum(
            connector_name="spotify",
            connector_album_identifier=identifier,
            title=album.name,
            artists=spotify_artist_credits(album.artists),
            barcode=normalize_barcode(album.external_ids.upc),
            format=facts.format,
            release_date=facts.release_date,
            covers=facts.covers,
            raw_metadata=spotify_album_dump(album),
        ),
        positions=tuple(
            TrackPosition(track.id, track.disc_number, track.track_number)
            for track in album.tracks.items
            if track.id and track.track_number is not None
        ),
    )


def spotify_playlist_track_dump(track: SpotifyTrack) -> JsonDict:
    """The track payload a playlist item stores, and its import converts.

    The album dump carries the cover art, because the conversion of this dump
    is where the album record of a playlist track comes from.
    """
    dump: JsonDict = track.model_dump()
    if track.album:
        dump["album"] = spotify_album_dump(track.album)
    return dump


def validate_non_empty[T](items: Sequence[object], empty_result: T) -> T | None:
    """Return empty_result if items is empty, None otherwise."""
    return empty_result if not items else None


def convert_spotify_track_to_connector(
    spotify_track: SpotifyTrack | Mapping[str, JsonValue],
) -> ConnectorTrack:
    """Convert Spotify track data to ConnectorTrack domain model."""
    track = (
        spotify_track
        if isinstance(spotify_track, SpotifyTrack)
        else SpotifyTrack.model_validate(spotify_track)
    )

    album = track.album
    release_date = None
    if album and album.release_date:
        date_str = album.release_date
        precision = album.release_date_precision
        try:
            release_date = parse_release_date(date_str, precision)
        except ValueError as e:
            logger.warning(f"Failed to parse release date '{date_str}': {e}")

    raw_isrc = track.external_ids.isrc
    return ConnectorTrack(
        connector_name="spotify",
        connector_track_identifier=track.id,
        title=track.name,
        artists=spotify_artist_credits(track.artists),
        album=album.name if album else None,
        album_identifier=album.id or None if album else None,
        disc_number=track.disc_number,
        track_number=track.track_number,
        album_artists=spotify_artist_credits(album.artists) if album else (),
        album_facts=_album_facts(album) if album else AlbumFacts(),
        duration_ms=track.duration_ms or None,
        release_date=release_date,
        isrc=normalize_isrc(raw_isrc) if raw_isrc else None,
        raw_metadata=track.model_dump(),
        last_updated=datetime.now(UTC),
    )


def _first_image_url(images: Sequence[Mapping[str, JsonValue]]) -> str | None:
    """The address of the first image, which is the largest one."""
    url = images[0].get("url") if images else None
    return url if isinstance(url, str) and url else None


def convert_spotify_playlist_to_connector(
    spotify_playlist: SpotifyPlaylist | Mapping[str, JsonValue],
) -> ConnectorPlaylist:
    """Convert Spotify playlist metadata to a ConnectorPlaylist without tracks."""
    playlist = (
        spotify_playlist
        if isinstance(spotify_playlist, SpotifyPlaylist)
        else SpotifyPlaylist.model_validate(spotify_playlist)
    )

    owner = playlist.owner.display_name or playlist.owner.id or None

    return ConnectorPlaylist(
        connector_name="spotify",
        connector_playlist_identifier=playlist.id,
        name=playlist.name,
        description=playlist.description,
        owner=owner,
        owner_id=playlist.owner.id or None,
        is_public=playlist.public or False,
        collaborative=playlist.collaborative,
        follower_count=playlist.followers.total if playlist.followers else None,
        cover_url=_first_image_url(playlist.images),
        track_count=playlist.items.total if playlist.items else None,
        raw_metadata={
            "items_href": playlist.items.href if playlist.items else None,
            "images": playlist.images,
            "total_tracks": playlist.items.total if playlist.items else None,
        },
        tracks_known=False,
        snapshot_id=playlist.snapshot_id,
        last_updated=datetime.now(UTC),
    )


def parse_spotify_timestamp(timestamp_str: str) -> datetime | None:
    """Parse a timestamp of Spotify, which is in UTC. None if it is invalid."""
    if not timestamp_str:
        return None

    try:
        # Spotify timestamp format: "2023-09-21T15:48:56Z"
        moment = datetime.fromisoformat(timestamp_str)
    except ValueError as e:
        logger.warning(
            f"Could not parse Spotify timestamp: {timestamp_str}, error: {e}"
        )
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def extract_track_metadata_for_playlist_item(
    spotify_track: SpotifyTrack | Mapping[str, JsonValue],
) -> JsonDict:
    """Extract minimal track metadata for playlist item storage."""
    track = (
        spotify_track
        if isinstance(spotify_track, SpotifyTrack)
        else SpotifyTrack.model_validate(spotify_track)
    )
    return {
        "track_name": track.name,
        "artist_names": [a.name for a in track.artists],
    }


_BLOCKED_BY: Final[Mapping[str, PlaybackAction]] = {
    "pausing": "pause",
    "resuming": "resume",
    "seeking": "seek",
    "skipping_next": "next",
    "skipping_prev": "previous",
}

# A small cover on a sharp screen.
_COVER_WIDTH: Final = 100


def convert_spotify_playing(playing: SpotifyCurrentlyPlaying) -> Playback | None:
    """What plays, in mixd's terms. None: nothing."""
    item = _playing_item(playing)
    if item is None:
        return None
    return Playback(
        is_playing=playing.is_playing,
        item=item,
        progress_ms=playing.progress_ms,
        blocked_actions=frozenset(
            action
            for reason, action in _BLOCKED_BY.items()
            if playing.actions.disallows.get(reason)
        ),
    )


def _playing_item(playing: SpotifyCurrentlyPlaying) -> PlayingItem | None:
    """The thing that plays. Without one, only a player that runs says something."""
    item = playing.item
    if item is None:
        if playing.currently_playing_type == "ad":
            return PlayingItem(kind="advert", title="Advertisement")
        if playing.is_playing:
            return PlayingItem(kind="unknown", title="Something without a name")
        return None
    if item.type == "episode":
        show = item.show
        return PlayingItem(
            kind="episode",
            title=item.name or "Untitled episode",
            artists=(show.name,) if show and show.name else (),
            image_url=_small_cover(item.images or (show.images if show else [])),
            duration_ms=item.duration_ms,
            url=item.external_urls.spotify,
        )
    return _playing_track(item)


def _playing_track(item: SpotifyPlayingItem) -> PlayingItem:
    """A song of the catalog, or a file of the user's own."""
    is_song = item.id is not None and not item.is_local
    return PlayingItem(
        kind="song" if is_song else "local_file",
        title=item.name or "Untitled",
        artists=tuple(artist.name for artist in item.artists if artist.name),
        image_url=_small_cover(item.album.images) if item.album else None,
        duration_ms=item.duration_ms,
        url=item.external_urls.spotify,
        song_id=item.id if is_song else None,
    )


def _small_cover(images: SpotifyImages) -> str | None:
    """The narrowest image that is still sharp, or the widest there is."""
    covers = sorted(
        (json_int(image.get("width")) or 0, url)
        for image in images
        if (url := json_str(image.get("url")))
    )
    sharp = (url for width, url in covers if width >= _COVER_WIDTH)
    return next(sharp, covers[-1][1] if covers else None)
