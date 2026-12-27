"""One album and one song of it, as each service answers when it is asked by id.

The contract suite runs the same cases over every service that declares
``album_lookup`` or ``song_lookup``. A service joins with one entry in
``SERVICE_LOOKUPS``.
"""

from collections.abc import Callable, Mapping
from typing import Final

from attrs import define

from src.infrastructure.connectors.apple.connector import AppleMusicConnector
from src.infrastructure.connectors.spotify.connector import SpotifyConnector
from tests.fixtures.service_search import Answer, http_client

ALBUM_ID: Final = "album-1"
# Spotify's ids have 22 characters.
SONG_ID: Final = "airbag".ljust(22, "0")
SECOND_SONG_ID: Final = "lucky".ljust(22, "0")


@define(frozen=True, slots=True)
class ServiceLookups:
    """How one service states OK Computer by Radiohead, and its first song."""

    connector: Callable[[Answer], AppleMusicConnector | SpotifyConnector]
    album: dict[str, object]
    song: dict[str, object]


def _apple(answer: Answer) -> AppleMusicConnector:
    connector = AppleMusicConnector()
    connector.client.cached_storefront = "us"
    connector.client._client = http_client(answer)
    return connector


def _spotify(answer: Answer) -> SpotifyConnector:
    connector = SpotifyConnector()
    connector._client._client = http_client(answer)
    return connector


_APPLE_ARTISTS = {
    "data": [{"id": "artist-1", "type": "artists", "attributes": {"name": "Radiohead"}}]
}
_SPOTIFY_ARTISTS = [{"id": "artist-1", "name": "Radiohead"}]


SERVICE_LOOKUPS: Final[Mapping[str, ServiceLookups]] = {
    "apple": ServiceLookups(
        _apple,
        album={
            "data": [
                {
                    "id": ALBUM_ID,
                    "type": "albums",
                    "attributes": {
                        "name": "OK Computer",
                        "artistName": "Radiohead",
                        "upc": "0634904078164",
                        "releaseDate": "1997-05-21",
                        "isSingle": False,
                        "isCompilation": False,
                        "artwork": {
                            "url": "https://img/{w}x{h}.jpg",
                            "width": 3000,
                            "height": 3000,
                        },
                    },
                    "relationships": {
                        "artists": _APPLE_ARTISTS,
                        "tracks": {
                            "data": [
                                {
                                    "id": identifier,
                                    "type": "songs",
                                    "attributes": {
                                        "discNumber": 1,
                                        "trackNumber": number,
                                    },
                                }
                                for number, identifier in enumerate(
                                    (SONG_ID, SECOND_SONG_ID), 1
                                )
                            ]
                        },
                    },
                }
            ]
        },
        song={
            "data": [
                {
                    "id": SONG_ID,
                    "type": "songs",
                    "attributes": {"name": "Airbag", "artistName": "Radiohead"},
                    "relationships": {"artists": _APPLE_ARTISTS},
                }
            ]
        },
    ),
    "spotify": ServiceLookups(
        _spotify,
        album={
            "albums": [
                {
                    "id": ALBUM_ID,
                    "name": "OK Computer",
                    "artists": _SPOTIFY_ARTISTS,
                    "album_type": "album",
                    "release_date": "1997-05-21",
                    "release_date_precision": "day",
                    "images": [{"url": "https://img/640x640.jpg", "width": 640}],
                    "external_ids": {"upc": "634904078164"},
                    "tracks": {
                        "items": [
                            {"id": SONG_ID, "disc_number": 1, "track_number": 1},
                            {"id": SECOND_SONG_ID, "disc_number": 1, "track_number": 2},
                        ]
                    },
                }
            ]
        },
        song={
            "tracks": [{"id": SONG_ID, "name": "Airbag", "artists": _SPOTIFY_ARTISTS}]
        },
    ),
}
