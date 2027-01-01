"""Apple Music connector facade and registry entry.

Apple Music connects in-app via MusicKit JS (``browser_bridge`` — browser-
mediated, not OAuth): the SPA fetches the developer token from
``GET /api/v1/connectors/apple/musickit-config``, runs
``music.authorize()`` on the app page itself, and the resulting Music User
Token is stored by ``interface/api/routes/apple_auth.py``. There is no
redirect URL to build, so ``build_auth_url`` is ``None``.

``AppleMusicConnector`` holds the API client, lists, takes and checks likes
(``hearts.py``), reads and fills playlists (``playlists.py``), reads songs and albums
by id, and satisfies the registry's ``Closeable`` cleanup contract.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import cast
from uuid import UUID

from attrs import define, evolve, field

from src.domain.entities import ConnectorPlaylist, ConnectorTrack, Track
from src.domain.entities.connector import LikeTraits, PlayPolling
from src.domain.entities.likes import (
    LikeResult,
    LikesPage,
    LikeToRemove,
    RemovalResult,
)
from src.domain.entities.shared import JsonValue
from src.domain.matching.album_enrichment import AlbumPayload
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.playlist.edits import SentReport, SongsAdded, nobody_asked
from src.infrastructure.connectors.apple import hearts
from src.infrastructure.connectors.apple.client import AppleMusicAPIClient
from src.infrastructure.connectors.apple.conversions import (
    apple_album_payload,
    apple_connector_track,
    apple_playlist_url,
    apple_song_from_payload,
)
from src.infrastructure.connectors.apple.playlists import (
    ApplePlaylists,
    parse_playlist_id,
)
from src.infrastructure.connectors.apple.storefront import resolve_storefront
from src.infrastructure.connectors.protocols import ConnectorConfig, SignInRules


@define(slots=True)
class AppleMusicConnector:
    """Apple Music connector holding the API client.

    Exposes the client for direct use and implements ``aclose()`` so the
    registry / UoW cleanup path can release the pooled httpx2 client.
    """

    _client: AppleMusicAPIClient = field(
        init=False, factory=AppleMusicAPIClient, repr=False
    )
    _playlists: ApplePlaylists = field(init=False, repr=False)

    def __attrs_post_init__(self) -> None:
        self._playlists = ApplePlaylists(self._client)

    @property
    def client(self) -> AppleMusicAPIClient:
        """Access to the underlying Apple Music API client."""
        return self._client

    async def get_likes(self, cursor: str | None = None) -> LikesPage:
        """Read one page of the user's hearts. Apple dates none of them."""
        return await hearts.read_hearts(self._client, cursor)

    async def add_likes(self, songs: Sequence[Track]) -> list[LikeResult]:
        """Give each song a heart. Apple also adds it to the user's library."""
        return await hearts.send_hearts(self._client, songs)

    async def remove_likes(self, likes: Sequence[LikeToRemove]) -> list[RemovalResult]:
        """Take each heart back. The song stays in the user's library."""
        return await hearts.remove_hearts(self._client, likes)

    async def check_likes(self, songs: Sequence[Track]) -> dict[UUID, bool]:
        """Whether each song has a heart, by the song's own id."""
        return await hearts.check_hearts(self._client, songs)

    async def fetch_user_playlists(self) -> list[ConnectorPlaylist]:
        """List every playlist of the user's library, without songs."""
        return await self._playlists.list_all()

    async def get_playlist(
        self,
        playlist_id: str,
        *,
        on_page: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> ConnectorPlaylist:
        """Read one playlist with every entry."""
        return await self._playlists.read(playlist_id, on_page)

    def parse_playlist_identifier(self, raw_input: str) -> str:
        """The library's id in what a user pasted."""
        return parse_playlist_id(raw_input)

    def convert_track_to_connector(
        self, track_data: Mapping[str, JsonValue]
    ) -> ConnectorTrack:
        """The stored song of a playlist item as a connector track."""
        return apple_song_from_payload(track_data)

    async def create_playlist(
        self, name: str, description: str, *, public: bool = False
    ) -> ConnectorPlaylist:
        """Create an empty playlist in the user's library."""
        return await self._playlists.create(name, description, public=public)

    async def has_songs(self, song_ids: Sequence[str]) -> dict[str, bool]:
        """Whether the catalog of the user's country still has each song."""
        return await self._playlists.has_songs(song_ids)

    async def add_songs(
        self,
        playlist_id: str,
        song_ids: Sequence[str],
        report: SentReport = nobody_asked,
    ) -> SongsAdded:
        """Add songs at the end, and wait until the playlist shows them."""
        return await self._playlists.add(playlist_id, song_ids, report)

    async def get_album_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, AlbumPayload]:
        """Read full album resources, 25 ids a request."""
        storefront = await resolve_storefront(self._client)
        if storefront is None:
            return BatchAnswers(unanswered=frozenset(identifiers))
        albums = await self._client.get_albums_by_ids(storefront, identifiers)
        return BatchAnswers(
            found={
                identifier: apple_album_payload(album)
                for identifier, album in albums.found.items()
                if album.attributes.name
            },
            unanswered=albums.unanswered,
        )

    async def get_track_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, ConnectorTrack]:
        """Read songs, 300 ids a request, under the ids they were asked for by."""
        storefront = await resolve_storefront(self._client)
        if storefront is None:
            return BatchAnswers(unanswered=frozenset(identifiers))
        lookup = await self._client.get_songs_by_ids(storefront, identifiers)
        named = {song.id: song for song in lookup.songs if song.attributes.name}
        return BatchAnswers(
            found={
                identifier: evolve(
                    apple_connector_track(song), connector_track_identifier=identifier
                )
                for identifier, song in named.items()
            },
            unanswered=frozenset(lookup.failed_values),
            unusable=frozenset(song.id for song in lookup.songs) - named.keys(),
        )

    async def aclose(self) -> None:
        """Close the underlying API client's HTTP connection pool."""
        await self._client.aclose()


def get_connector_config() -> ConnectorConfig:
    """Apple Music connector configuration."""
    from src.infrastructure.connectors.apple import factory as play_factory
    from src.infrastructure.connectors.apple.matching_provider import (
        AppleMusicMatchingProvider,
    )
    from src.infrastructure.connectors.apple.recently_played_importer import (
        FINGERPRINT_LENGTH,
    )

    return {
        "factory": AppleMusicConnector,
        "matching_provider_factory": lambda connector: AppleMusicMatchingProvider(
            cast("AppleMusicConnector", connector).client
        ),
        # No metrics yet — enrichment is out of scope this cycle.
        "metrics": {},
        "display_name": "Apple Music",
        "category": "streaming",
        "auth_method": "browser_bridge",
        "capabilities": frozenset({
            "history_import_api",
            "likes_import",
            "likes_export",
            "likes_check",
            "playlist_import",
            "playlist_export",
            "album_lookup",
            "song_lookup",
        }),
        "capability_notes": {
            "likes_import": (
                "Apple Music doesn't say when you liked a song, so a like gets the"
                " time of the import that brings it."
            ),
            "likes_export": (
                "Apple Music also adds each song to your library when mixd likes it"
                " there. It stays in your library when mixd takes the like back, and"
                " you can only remove it there by hand. A song that Apple says you"
                " dislike is left alone."
            ),
        },
        "likes": LikeTraits(means="yah", by_id=True),
        # In-app MusicKit connect — no redirect URL exists for this method.
        "build_auth_url": None,
        "play_importer_factories": {
            "incremental": play_factory.create_recently_played_importer
        },
        "import_options": frozenset({"force"}),
        "play_resolver_factory": play_factory.create_play_resolver,
        # When the last window isn't found again, one page is all that is stored.
        "play_polling": PlayPolling(window=FINGERPRINT_LENGTH, dated=False),
        "needs_isrc": True,
        "sign_in": SignInRules(country_key="storefront"),
        # Each country has its own catalog, and the ids are those of the user's.
        "track_url": lambda song_id: (
            f"https://music.apple.com/*/song/{song_id}" if song_id.isdigit() else None
        ),
        "playlist_url": lambda _, raw_metadata: apple_playlist_url(raw_metadata),
        "playlist_without_link": (
            "This playlist is private, so it has no link. You find it in the Music"
            " app, in your library under Playlists."
        ),
        "public_playlist_note": (
            "Anyone with the link can open a public playlist. Apple Music also shows"
            " it on your profile and in search, with your name. It stays public:"
            " mixd can't change that later."
        ),
        "artist_url": lambda artist_id: f"https://music.apple.com/artist/{artist_id}",
        # Under the country of the editor who added it.
        "artist_address": lambda artist_id: (
            f"https://music.apple.com/*/artist/{artist_id}"
        ),
        "album_url": lambda album: (
            f"https://music.apple.com/album/{album.connector_album_identifier}"
        ),
    }
