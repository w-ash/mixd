"""A user's likes as a service has them, for the contract suite and the likes syncs.

``SERVICE_LIKES`` builds each real connector over an API that answers from a
``RemoteLikes``: a service with a likes capability joins the shared cases with one
entry. ``FakeLikesService`` is a connector of its own that reads, writes and checks,
for what no real one does in both directions yet.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final, override
from urllib.parse import parse_qs, unquote
from uuid import UUID
from zlib import crc32

from attrs import define, field
import httpx2
from tenacity import wait_none

from src.domain.entities import ConnectorTrack, Track
from src.domain.entities.connector import LikeTraits
from src.domain.entities.likes import LikedSong, LikeResult, LikesPage
from src.domain.matching.types import (
    MatchFailure,
    MatchFailureReason,
    RawProviderMatch,
)
from src.infrastructure.connectors._shared.matching_provider import (
    BaseMatchingProvider,
    IsrcOnly,
    MatchStrategy,
)
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.apple.connector import AppleMusicConnector
from src.infrastructure.connectors.lastfm import LastFMConnector
from src.infrastructure.connectors.protocols import ConnectorConfig
from src.infrastructure.connectors.spotify import SpotifyConnector
from tests.fixtures.connector_transport import FakeTokenStorage
from tests.fixtures.factories import make_connector_track


@define
class RemoteLikes:
    """What one user likes on a service, the latest first, by the title of the song.

    A song's id there is its title.
    """

    liked: dict[str, datetime] = field(factory=dict)
    # Titles that the service takes no like for.
    refuses: frozenset[str] = frozenset()
    # Titles whose like gets no answer, though it may have arrived.
    loses: frozenset[str] = frozenset()
    # Titles that a search by ISRC finds there.
    has: frozenset[str] = frozenset()
    # Titles that the user dislikes there, on a service that knows that.
    disliked: set[str] = field(factory=set)
    # Every request fails.
    down: bool = False


def _spotify(remote: RemoteLikes) -> SpotifyConnector:
    def saved_tracks(request: httpx2.Request) -> dict[str, object]:
        start = int(request.url.params["offset"])
        size = int(request.url.params["limit"])
        entries = list(remote.liked.items())
        return {
            "total": len(entries),
            "next": "more" if start + size < len(entries) else None,
            "items": [
                {
                    "added_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "track": {
                        "id": title,
                        "name": title,
                        "artists": [{"id": "a1", "name": "Radiohead"}],
                        "duration_ms": 238_640,
                    },
                }
                for title, at in entries[start : start + size]
            ],
        }

    def answer(request: httpx2.Request) -> httpx2.Response:
        if remote.down:
            return httpx2.Response(400, json={"error": {"message": "down"}})
        if request.url.path.endswith("/me/library/contains"):
            uris = request.url.params["uris"].split(",")
            saved = [uri.removeprefix("spotify:track:") in remote.liked for uri in uris]
            return httpx2.Response(200, json=saved)
        return httpx2.Response(200, json=saved_tracks(request))

    connector = SpotifyConnector()
    connector._client._client = httpx2.AsyncClient(
        base_url="https://api.spotify.com/v1", transport=httpx2.MockTransport(answer)
    )
    return connector


def _lastfm(remote: RemoteLikes) -> LastFMConnector:
    def answer(request: httpx2.Request) -> httpx2.Response:
        # Last.fm decodes every value twice.
        [title] = parse_qs(request.content.decode())["track"]
        title = unquote(title)
        if title in remote.loses:
            raise httpx2.ReadTimeout("slow", request=request)
        if remote.down or title in remote.refuses:
            return httpx2.Response(200, json={"error": 6, "message": "No such track"})
        remote.liked = {title: datetime.now(UTC), **remote.liked}
        return httpx2.Response(200, json={})

    connector = LastFMConnector(api_key="key", api_secret="secret")
    connector._client._storage = FakeTokenStorage(StoredToken(session_key="sk"))
    connector._client._retry_policy.wait = wait_none()
    connector._client._client._transport = httpx2.MockTransport(answer)
    return connector


def _apple(remote: RemoteLikes) -> AppleMusicConnector:
    def attributes(title: str) -> dict[str, object]:
        return {
            "name": title,
            "artistName": "Radiohead",
            "albumName": "Pablo Honey",
            "durationInMillis": 200_000,
        }

    def in_playlist(title: str) -> dict[str, object]:
        play_params = {"id": f"i.{title}", "isLibrary": True, "catalogId": title}
        return {
            "id": f"i.{title}",
            "type": "library-songs",
            "attributes": attributes(title) | {"playParams": play_params},
        }

    def in_catalog(title: str) -> dict[str, object]:
        known = attributes(title) | {
            "isrc": isrc_of(title),
            "inFavorites": title in remote.liked,
        }
        return {"id": title, "type": "songs", "attributes": known}

    def rating(title: str) -> dict[str, object]:
        value = 1 if title in remote.liked else -1
        return {"id": title, "type": "ratings", "attributes": {"value": value}}

    def playlists() -> list[dict[str, object]]:
        flags = {"canEdit": False, "hasCatalog": False, "isPublic": False}
        favorites = {
            "id": "p.1",
            "type": "library-playlists",
            "attributes": {"name": "Favorite Songs"} | flags,
        }
        return [favorites] if remote.liked else []

    def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        asked = request.url.params.get("ids", "").split(",")
        title = path.rpartition("/")[2]
        if request.method == "PUT" and title in remote.loses:
            raise httpx2.ReadTimeout("slow", request=request)
        if remote.down or (request.method == "PUT" and title in remote.refuses):
            return httpx2.Response(400, json={"errors": [{"status": "400"}]})
        if request.method == "PUT":
            remote.liked = {title: datetime.now(UTC), **remote.liked}
            return httpx2.Response(200, json={"data": [rating(title)]})
        match path:
            case "/v1/me/storefront":
                tags = {"supportedLanguageTags": ["en-US"]}
                data = [{"id": "us", "type": "storefronts", "attributes": tags}]
            case "/v1/me/library/playlists":
                data = playlists()
            case "/v1/me/library/playlists/p.1/tracks":
                start = int(request.url.params.get("offset", 0))
                end = start + int(request.url.params["limit"])
                more = (
                    {"next": f"{path}?offset={end}"} if end < len(remote.liked) else {}
                )
                return httpx2.Response(
                    200,
                    json={
                        "data": [in_playlist(t) for t in [*remote.liked][start:end]],
                        "meta": {"total": len(remote.liked)},
                    }
                    | more,
                )
            case "/v1/me/ratings/songs":
                rated = remote.liked.keys() | remote.disliked
                data = [rating(t) for t in asked if t in rated]
            case "/v1/catalog/us/songs":
                isrcs = request.url.params.get("filter[isrc]", "").split(",")
                found = [t for t in remote.has if isrc_of(t) in isrcs]
                data = [in_catalog(t) for t in found or asked if t]
            case _:
                return httpx2.Response(404, json={"errors": [{"status": "404"}]})
        return httpx2.Response(200, json={"data": data})

    connector = AppleMusicConnector()
    client = connector.client
    client.cached_storefront = "us"
    client._retry_policy.wait = wait_none()
    client._storage = FakeTokenStorage(StoredToken(access_token="mut"))
    client._client = httpx2.AsyncClient(
        base_url="https://api.music.apple.com", transport=httpx2.MockTransport(answer)
    )
    return connector


SERVICE_LIKES: Final[Mapping[str, Callable[[RemoteLikes], object]]] = {
    "apple": _apple,
    "lastfm": _lastfm,
    "spotify": _spotify,
}


def isrc_of(title: str) -> str:
    """The ISRC of the song with this title, here and at every service."""
    return f"GBAYE{crc32(title.encode()) % 10**7:07d}"


class FakeLikesService:
    """A connector that lists, takes and checks likes. It finds a song by its title.

    With ``by_id`` it takes a like only by its own id of the song.
    """

    def __init__(self, page_size: int = 50, *, by_id: bool = False) -> None:
        self.by_id = by_id
        # The title of each song that was looked for, in order.
        self.looked_for: list[str] = []
        # Titles that a search doesn't find.
        self.lacks: frozenset[str] = frozenset()
        # How many songs each lookup was about, in order.
        self.lookups: list[int] = []
        # What a search raises.
        self.search_error: Exception | None = None
        # What happens while the service looks for a song.
        self.on_search: Callable[[Track], Awaitable[None]] | None = None
        self.likes: list[LikedSong] = []
        self.page_size = page_size
        self.asked: list[str] = []
        # The title of each song that was sent, in order.
        self.sent: list[str] = []
        self.refuses: frozenset[str] = frozenset()
        # How many of the next likes it refuses, whatever the song.
        self.refuses_next = 0

    def like(self, title: str, liked_at: datetime | None) -> None:
        """The user, or mixd, likes a song there. It becomes the first of the list."""
        self.likes.insert(0, LikedSong(self._record(title), liked_at))

    def _record(self, title: str) -> ConnectorTrack:
        return make_connector_track(
            f"id-{title}", "newfm", title=title, isrc=isrc_of(title)
        )

    async def get_likes(self, cursor: str | None = None) -> LikesPage:
        self.asked.append("likes")
        start = int(cursor or 0)
        end = start + self.page_size
        return LikesPage(
            self.likes[start:end],
            cursor=str(end) if end < len(self.likes) else None,
            total=len(self.likes),
        )

    async def add_likes(self, songs: Sequence[Track]) -> list[LikeResult]:
        self.asked.append("likes_export")
        results: list[LikeResult] = []
        for song in songs:
            if self.by_id and "newfm" not in song.connector_track_identifiers:
                results.append(LikeResult("unsendable"))
                continue
            self.sent.append(song.title)
            if song.title in self.refuses or self.refuses_next:
                self.refuses_next = max(0, self.refuses_next - 1)
                results.append(LikeResult("failed", "refused"))
                continue
            self.like(song.title, datetime.now(UTC))
            results.append(LikeResult("liked"))
        return results

    async def check_likes(self, songs: Sequence[Track]) -> dict[UUID, bool]:
        self.asked.append("likes_check")
        liked = {like.song.title for like in self.likes}
        return {song.id: song.title in liked for song in songs}


class FakeSearch(BaseMatchingProvider):
    """Finds a song by its ISRC."""

    def __init__(self, service: FakeLikesService) -> None:
        self._service = service

    @property
    @override
    def service_name(self) -> str:
        return "newfm"

    @override
    def _match_strategy(self) -> MatchStrategy:
        return IsrcOnly(match_by_isrc=self._look_up)

    async def _look_up(
        self, songs: list[Track]
    ) -> tuple[dict[UUID, RawProviderMatch], list[MatchFailure]]:
        self._service.lookups.append(len(songs))
        return await self._match_each(songs, "isrc", self._find)

    async def _find(
        self, song: Track
    ) -> tuple[RawProviderMatch | None, MatchFailure | None]:
        self._service.looked_for.append(song.title)
        if self._service.search_error is not None:
            raise self._service.search_error
        if self._service.on_search is not None:
            await self._service.on_search(song)
        if song.title in self._service.lacks:
            return None, MatchFailure(
                song.id, MatchFailureReason.NO_RESULTS, "newfm", "isrc"
            )
        return RawProviderMatch(
            connector_id=f"id-{song.title}",
            match_method="isrc",
            service_data={
                "title": song.title,
                "artist": song.artists[0].credited_name,
                "duration_ms": song.duration_ms,
                "isrc": song.isrc,
            },
        ), None


def fake_likes_config(
    service: FakeLikesService, *, newest_first: bool = True
) -> ConnectorConfig:
    """What a connector package would declare for this service."""
    return {
        "factory": lambda: service,
        "metrics": {},
        "display_name": "New FM",
        "category": "streaming",
        "auth_method": "none",
        "capabilities": frozenset({"likes_import", "likes_export", "likes_check"}),
        "likes": LikeTraits(
            worth="yah", newest_first=newest_first, by_id=service.by_id
        ),
        "matching_provider_factory": lambda _: FakeSearch(service),
        "needs_isrc": True,
        "build_auth_url": None,
    }
