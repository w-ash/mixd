"""One song, as each service's API states it.

The contract suite runs the same cases over every service that turns its own
songs into library tracks. A service joins with one entry in ``SERVICE_SONGS``.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Final
from unittest.mock import AsyncMock

from attrs import define

from src.domain.entities import ConnectorTrack
from src.infrastructure.connectors._shared.inward_track_resolver import (
    WritePlanningResolver,
)
from src.infrastructure.connectors.apple.client import CatalogSongsLookup
from src.infrastructure.connectors.apple.conversions import apple_connector_track
from src.infrastructure.connectors.apple.inward_resolver import AppleMusicInwardResolver
from src.infrastructure.connectors.apple.models import AppleMusicSong
from src.infrastructure.connectors.spotify.client import SpotifyTracksFetch
from src.infrastructure.connectors.spotify.conversions import (
    convert_spotify_track_to_connector,
)
from src.infrastructure.connectors.spotify.inward_resolver import SpotifyInwardResolver
from src.infrastructure.connectors.spotify.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyExternalIds,
    SpotifyTrack,
)
from src.infrastructure.connectors.tidal.conversions import tidal_connector_track
from src.infrastructure.connectors.tidal.inward_resolver import TidalInwardResolver
from src.infrastructure.connectors.tidal.models import tidal_track_detail_from_document
from tests.fixtures.factories import make_spotify_track, make_tidal_track_document


@define(frozen=True, slots=True, kw_only=True)
class Song:
    """The facts that a service states about one song."""

    id: str = "song-1"
    title: str = "Creep"
    artist: str = "Radiohead"
    album: str = "Pablo Honey"
    seconds: int = 239
    isrc: str | None = "GBAYE9200070"


@define(frozen=True, slots=True)
class ServiceSongs:
    """How one service answers for songs, and what mixd makes of an answer."""

    # The song as the service's own adapter converts it, which is how a like
    # or a playlist entry arrives.
    record: Callable[[Song], ConnectorTrack]
    # The play resolver, over a client that knows only the given songs. The
    # mock is the call that a lookup makes.
    resolver: Callable[[Sequence[Song]], tuple[WritePlanningResolver, AsyncMock]]


def _apple_song(song: Song) -> AppleMusicSong:
    return AppleMusicSong.model_validate({
        "id": song.id,
        "type": "songs",
        "attributes": {
            "name": song.title,
            "artistName": song.artist,
            "albumName": song.album,
            "durationInMillis": song.seconds * 1000,
            "isrc": song.isrc,
            "discNumber": 1,
            "trackNumber": 2,
        },
        "relationships": {
            "albums": {"data": [{"id": "album-1", "type": "albums"}]},
            "artists": {
                "data": [{"id": "artist-1", "attributes": {"name": song.artist}}]
            },
        },
    })


def _apple_resolver(
    songs: Sequence[Song],
) -> tuple[WritePlanningResolver, AsyncMock]:
    client = AsyncMock(cached_storefront="us")
    client.get_songs_by_ids.return_value = CatalogSongsLookup(
        songs=[_apple_song(song) for song in songs], failed_values=[]
    )
    return AppleMusicInwardResolver(client=client), client.get_songs_by_ids


def _spotify_track(song: Song) -> SpotifyTrack:
    artist = SpotifyArtist(id="artist-1", name=song.artist)
    return make_spotify_track(
        song.id,
        song.title,
        artists=[artist],
        album=SpotifyAlbum(
            id="album-1",
            name=song.album,
            artists=[artist],
            release_date="1993-02-22",
            release_date_precision="day",
        ),
        duration_ms=song.seconds * 1000,
        external_ids=SpotifyExternalIds(isrc=song.isrc),
        disc_number=1,
        track_number=2,
    )


def _spotify_resolver(
    songs: Sequence[Song],
) -> tuple[WritePlanningResolver, AsyncMock]:
    connector = AsyncMock()
    connector.get_tracks_by_ids.return_value = SpotifyTracksFetch(
        tracks={song.id: _spotify_track(song) for song in songs}
    )
    return SpotifyInwardResolver(connector), connector.get_tracks_by_ids


def _tidal_document(song: Song):
    return make_tidal_track_document(
        track_id=song.id,
        title=song.title,
        isrc=song.isrc,
        duration=f"PT{song.seconds}S",
        artists=(song.artist,),
        album_ids=("album-1",),
        album_titles=(song.album,),
    )


def _tidal_record(song: Song) -> ConnectorTrack:
    detail = tidal_track_detail_from_document(_tidal_document(song))
    assert detail is not None
    return tidal_connector_track(detail)


def _tidal_resolver(
    songs: Sequence[Song],
) -> tuple[WritePlanningResolver, AsyncMock]:
    documents = {song.id: _tidal_document(song) for song in songs}

    async def _get_track(track_id: str, _country_code: str):
        return documents.get(track_id)

    client = AsyncMock()
    client.get_track.side_effect = _get_track
    return TidalInwardResolver(client=client), client.get_track


SERVICE_SONGS: Final[Mapping[str, ServiceSongs]] = {
    "apple": ServiceSongs(
        lambda song: apple_connector_track(_apple_song(song)), _apple_resolver
    ),
    "spotify": ServiceSongs(
        lambda song: convert_spotify_track_to_connector(_spotify_track(song)),
        _spotify_resolver,
    ),
    "tidal": ServiceSongs(_tidal_record, _tidal_resolver),
}
