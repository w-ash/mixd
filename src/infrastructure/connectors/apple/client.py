"""Apple Music API client — pure API wrapper using native httpx2.

Thin async wrappers around the Apple Music API on ``BaseAPIClient``: every
public method runs through ``_api_call`` (rate limiting, centralized tenacity
retry policy, logging context, error suppression).

Authentication is two-layered:
- The developer token (an ES256 JWT minted locally by
  ``DeveloperTokenProvider``) rides on EVERY request as a bearer, injected by
  ``AppleMusicDeveloperAuth`` on the pooled client. There is no refresh flow.
- The per-user Music User Token (MUT) is loaded from token storage (service
  key ``"apple"``, ``access_token`` field) and injected per-call as the
  ``Music-User-Token`` header, on ``/v1/me/*`` endpoints and where a catalog
  song shall say whether the user likes it. MUTs cannot be
  refreshed: when Apple rejects one — HTTP 403 on such a request,
  body ``{code: "40300", title: "Forbidden", detail: "Invalid
  authentication"}`` — the client raises ``ConnectorAuthRequiredError`` and
  best-effort records ``extra_data["reauth_required"]`` on the stored token
  so the connector status surface can prompt re-authorization. A 403 can also be
  about the song or playlist of the request, so the client asks for the storefront
  first, which any working MUT may read. A 403 on a
  request without a MUT stays an instance-flavored permanent
  error. 401 is the developer token being rejected (instance
  configuration), never a per-user condition.
"""

from collections.abc import Mapping, Sequence
import contextlib
from http import HTTPStatus
from itertools import batched
from typing import ClassVar, Final, override

from attrs import define, field
import httpx2
from pydantic import ValidationError
from tenacity import AsyncRetrying

from src.config import get_logger, settings
from src.domain.entities.shared import JsonDict
from src.domain.exceptions import (
    ConnectorInstanceError,
    PlaylistAccessRefusedError,
    ServiceUnavailableError,
)
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.connectors._shared.connections import (
    load_required_access_token,
    service_label,
    sign_in_required,
)
from src.infrastructure.connectors._shared.http_client import (
    make_apple_client,
    parse_json_response,
)
from src.infrastructure.connectors._shared.retry_policies import (
    RetryPolicyFactory,
)
from src.infrastructure.connectors._shared.token_storage import (
    TokenStorage,
)
from src.infrastructure.connectors.apple.auth import (
    AppleMusicDeveloperAuth,
    DeveloperTokenProvider,
)
from src.infrastructure.connectors.apple.error_classifier import (
    MUT_HEADER,
    AppleMusicErrorClassifier,
    first_json_api_error,
    indicates_user_token_rejection,
    is_music_user_token_request,
)
from src.infrastructure.connectors.apple.models import (
    AppleMusicAlbum,
    AppleMusicAlbumsResponse,
    AppleMusicAlbumTracks,
    AppleMusicCreatedPlaylist,
    AppleMusicCreatedPlaylistResponse,
    AppleMusicLibraryPlaylist,
    AppleMusicLibraryPlaylistResponse,
    AppleMusicLibraryPlaylistsResponse,
    AppleMusicPlaylistTracksResponse,
    AppleMusicRatingsResponse,
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
    AppleMusicSongsResponse,
    AppleMusicStorefront,
    AppleMusicStorefrontResponse,
)
from src.infrastructure.connectors.base import BaseAPIClient

logger = get_logger(__name__).bind(service="apple_client")

# Token-storage service key for the per-user Music User Token.
APPLE_SERVICE: Final = "apple"


@define(frozen=True, slots=True)
class CatalogSongsLookup:
    """Merged outcome of a chunked catalog lookup.

    ``failed_values`` are the input values (ISRCs or ids) whose chunk request
    failed after retries — they are UNANSWERED, not absent from the catalog.
    Callers must not read them as "no results": the matching provider records
    them as API errors and the inward resolver leaves them off the no-match
    backoff clock.
    """

    songs: list[AppleMusicSong]
    failed_values: list[str]


# Apple documents a 25-code cap for filter[isrc] lookups.
CATALOG_ISRC_CHUNK_SIZE: Final = 25
# Apple documents a 300-id cap for /catalog/{storefront}/songs?ids=.
CATALOG_IDS_CHUNK_SIZE: Final = 300
# filter[equivalents] accepts up to ~300 ids per request.
CATALOG_EQUIVALENTS_CHUNK_SIZE: Final = 300

# Apple documents a 100-id cap for /catalog/{storefront}/albums?ids=. Each album
# brings up to 300 songs, so mixd asks for fewer.
CATALOG_ALBUMS_CHUNK_SIZE: Final = 25

# Fixed page size for /v1/me/recent/played/tracks — the endpoint maximum
# (limit=50 → 400 with code "40005", "less than or equal to 30").
RECENTLY_PLAYED_LIMIT: Final = 30

# The maximum that Apple documents for the tracks of a library playlist.
PLAYLIST_TRACKS_LIMIT: Final = 100
# Apple documents no cap for /v1/me/ratings/songs?ids=.
RATINGS_CHUNK_SIZE: Final = 25

_STOREFRONT_PATH: Final = "/v1/me/storefront"
_PLAYLISTS_PATH: Final = "/v1/me/library/playlists"
# Stands for a 404 where that is an answer.
_NOT_FOUND: Final[JsonDict] = {"data": []}


@define(slots=True)
class AppleMusicAPIClient(BaseAPIClient):
    """Pure Apple Music API client using native httpx2.

    Example:
        >>> client = AppleMusicAPIClient()
        >>> storefront = await client.get_storefront()
        >>> lookup = await client.get_songs_by_isrc("us", ["USUM72309818"])
        >>> lookup.songs, lookup.failed_values
    """

    _SUPPRESS_ERRORS: ClassVar[tuple[type[BaseException], ...]] = (
        httpx2.HTTPStatusError,
        httpx2.RequestError,
        ServiceUnavailableError,
    )

    _token_provider: DeveloperTokenProvider = field(init=False, repr=False)
    _retry_policy: AsyncRetrying = field(init=False, repr=False)
    _client: httpx2.AsyncClient = field(init=False, repr=False)
    _storage: TokenStorage = field(init=False, repr=False)
    _user_id: str = field(init=False, repr=False)
    _music_user_token: str | None = field(init=False, default=None, repr=False)
    _storefront: str | None = field(init=False, default=None, repr=False)

    def __attrs_post_init__(self) -> None:
        """Initialize token storage, retry policy, and long-lived pooled client."""
        logger.debug("Initializing Apple Music API client")
        from src.infrastructure.connectors._shared.token_storage import (
            get_token_storage,
        )
        from src.infrastructure.persistence.database.user_context import (
            get_current_user_id_from_context,
        )

        self._storage = get_token_storage()
        self._user_id = get_current_user_id_from_context()
        self._token_provider = DeveloperTokenProvider()

        self._retry_policy = RetryPolicyFactory.for_service(
            "apple",
            AppleMusicErrorClassifier(),
            settings.api.apple,
        )
        self._client = make_apple_client(AppleMusicDeveloperAuth(self._token_provider))

    @override
    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    # -------------------------------------------------------------------------
    # Auth plumbing
    # -------------------------------------------------------------------------

    async def _music_user_headers(self) -> dict[str, str]:
        """Header block for calls about the user; loads and caches the stored MUT.

        Raises:
            ConnectorAuthRequiredError: No working Music User Token is stored
                for this user.
        """
        token = self._music_user_token
        if token is None:
            token = await load_required_access_token(
                self._storage, APPLE_SERVICE, self._user_id
            )
            self._music_user_token = token
        return {MUT_HEADER: token}

    async def _raise_if_auth_rejected(self, response: httpx2.Response) -> None:
        """Convert Apple's auth rejections into actionable domain errors.

        401 rejects the developer token — an instance configuration problem
        (no reauth marker: the user cannot fix it by re-authorizing). A 403
        on a request with a Music User Token is Apple rejecting that token —
        the body is ``code "40300" / "Invalid authentication"`` with no
        token-marker string, and dev-token failures use 401 instead — so the
        user must re-authorize (MUTs cannot refresh), and the stored sign-in is
        marked as rejected. Exempt 403s: one on a request without a MUT (an
        instance problem, left to ``raise_for_status`` and the
        classifier), one explicitly naming the developer token, and one while the
        token still works for the storefront. Any
        other status falls through to ``raise_for_status`` and the ordinary
        classifier path.

        Raises:
            ServiceUnavailableError: If the storefront gave no answer, so nobody
                knows which of the two Apple refused.
        """
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            raise ConnectorInstanceError(
                APPLE_SERVICE, label=service_label(APPLE_SERVICE)
            )
        if response.status_code != HTTPStatus.FORBIDDEN:
            return
        if not is_music_user_token_request(response.request):
            return
        if not indicates_user_token_rejection(first_json_api_error(response)):
            return
        token = response.request.headers[MUT_HEADER]
        if response.request.url.path != _STOREFRONT_PATH and await self._still_works(
            token
        ):
            return
        # The cached MUT is dead — drop it, and the storefront memoized off
        # it, so a later call reloads storage.
        self._music_user_token = None
        self._storefront = None
        await self._mark_rejected(token)
        raise sign_in_required(APPLE_SERVICE)

    async def _still_works(self, token: str) -> bool:
        """Whether Apple takes this token for a request that names nothing."""
        with contextlib.suppress(httpx2.RequestError):
            response = await self._client.get(
                _STOREFRONT_PATH, headers={MUT_HEADER: token}
            )
            if response.is_success:
                return True
            if response.status_code == HTTPStatus.FORBIDDEN:
                return False
        raise ServiceUnavailableError("Apple Music refused it, and did not say why")

    def forget_sign_in(self) -> None:
        """Read the stored sign-in again for the next request.

        A long write calls it now and then, so that a disconnect ends the write.
        """
        self._music_user_token = None

    async def _mark_rejected(self, token: str) -> None:
        """Best-effort: a storage failure must not mask the error being raised."""
        try:
            await self._storage.mark_rejected(APPLE_SERVICE, self._user_id, token)
        except Exception:
            logger.warning("Failed to mark the Apple Music sign-in", exc_info=True)

    async def _get_as_user(
        self,
        url: str | httpx2.URL,
        params: Mapping[str, str | int] | None = None,
        *,
        absent: JsonDict | None = None,
    ) -> JsonDict:
        """Pure implementation without retry logic, with the Music User Token.

        ``absent`` is the answer that a 404 stands for, where it is one.
        """
        headers = await self._music_user_headers()
        response = await self._client.get(url, params=params, headers=headers)
        await self._raise_if_auth_rejected(response)
        if absent is not None and response.status_code == HTTPStatus.NOT_FOUND:
            return absent
        _ = response.raise_for_status()
        return parse_json_response(response)

    # -------------------------------------------------------------------------
    # Storefront
    # -------------------------------------------------------------------------

    @property
    def cached_storefront(self) -> str | None:
        """Storefront id memoized on this instance by ``resolve_storefront``.

        Invalidated with the MUT cache when Apple rejects the user token —
        a re-authorization can change the storefront.
        """
        return self._storefront

    @cached_storefront.setter
    def cached_storefront(self, value: str | None) -> None:
        self._storefront = value

    async def get_storefront(self) -> AppleMusicStorefront | None:
        """Fetch the authorized user's storefront (requires Music-User-Token)."""
        data = await self._api_call(
            "get_apple_storefront", self._get_as_user, _STOREFRONT_PATH
        )
        if data is None:
            return None
        parsed = AppleMusicStorefrontResponse.model_validate(data)
        return parsed.data[0] if parsed.data else None

    # -------------------------------------------------------------------------
    # Catalog lookups
    # -------------------------------------------------------------------------

    async def get_songs_by_isrc(
        self, storefront: str, isrcs: Sequence[str]
    ) -> CatalogSongsLookup:
        """Look up catalog songs by ISRC, chunked at 25 codes per request.

        Results are merged in request order. One ISRC can match multiple
        catalog songs (re-releases), and unmatched codes simply return
        nothing — correlate by ``attributes.isrc``, not by position. ISRCs
        whose chunk request failed come back in ``failed_values``.
        """
        return await self._get_catalog_songs(
            "get_apple_songs_by_isrc",
            storefront,
            "filter[isrc]",
            isrcs,
            CATALOG_ISRC_CHUNK_SIZE,
        )

    async def get_songs_by_ids(
        self, storefront: str, ids: Sequence[str]
    ) -> CatalogSongsLookup:
        """Fetch catalog songs by id via ``?ids=``, chunked at 300 per request.

        Each states its artists with their names, so that an id can be told from
        the one beside it.
        """
        return await self._get_catalog_songs(
            "get_apple_songs_by_ids",
            storefront,
            "ids",
            ids,
            CATALOG_IDS_CHUNK_SIZE,
            asking_for={"include": "artists"},
        )

    async def get_songs_with_favorites(
        self, storefront: str, ids: Sequence[str]
    ) -> CatalogSongsLookup:
        """Fetch catalog songs that say whether the user likes them (requires MUT)."""
        return await self._get_catalog_songs(
            "get_apple_songs_with_favorites",
            storefront,
            "ids",
            ids,
            CATALOG_IDS_CHUNK_SIZE,
            asking_for={"extend": "inFavorites"},
            as_user=True,
        )

    async def get_song_equivalents(
        self, storefront: str, ids: Sequence[str]
    ) -> CatalogSongsLookup:
        """Resolve cross-storefront equivalents via ``filter[equivalents]``."""
        return await self._get_catalog_songs(
            "get_apple_song_equivalents",
            storefront,
            "filter[equivalents]",
            ids,
            CATALOG_EQUIVALENTS_CHUNK_SIZE,
        )

    async def _get_catalog_songs(
        self,
        operation: str,
        storefront: str,
        param: str,
        values: Sequence[str],
        chunk_size: int,
        *,
        asking_for: Mapping[str, str] | None = None,
        as_user: bool = False,
    ) -> CatalogSongsLookup:
        """Shared chunk-and-merge loop for the catalog songs endpoint.

        A chunk whose request fails after retries contributes no songs; its
        input values are surfaced in ``failed_values`` so callers can tell
        "unanswered" from "absent from the catalog". The remaining chunks
        still return.
        """
        songs: list[AppleMusicSong] = []
        failed_values: list[str] = []
        for start in range(0, len(values), chunk_size):
            chunk = list(values[start : start + chunk_size])
            data = await self._api_call(
                operation,
                self._get_as_user if as_user else self._get_from_catalog,
                f"/v1/catalog/{storefront}/songs",
                {param: ",".join(chunk), **(asking_for or {})},
            )
            if data is None:
                logger.warning(
                    f"Apple Music catalog lookup failed for {len(chunk)} values",
                    operation=operation,
                    requested=len(chunk),
                )
                failed_values.extend(chunk)
                continue
            songs.extend(AppleMusicSongsResponse.model_validate(data).data)
        return CatalogSongsLookup(songs=songs, failed_values=failed_values)

    async def get_albums_by_ids(
        self, storefront: str, ids: Sequence[str]
    ) -> BatchAnswers[str, AppleMusicAlbum]:
        """Fetch catalog albums with every page of their tracks.

        An album with a page that did not arrive is ``unanswered``: a short list
        looks complete to a reader.
        """
        found: dict[str, AppleMusicAlbum] = {}
        unanswered: set[str] = set()
        for chunk in batched(ids, CATALOG_ALBUMS_CHUNK_SIZE, strict=False):
            data = await self._api_call(
                "get_apple_albums_by_ids",
                self._get_from_catalog,
                f"/v1/catalog/{storefront}/albums",
                {"ids": ",".join(chunk), "include": "artists"},
            )
            if data is None:
                unanswered.update(chunk)
                continue
            for album in AppleMusicAlbumsResponse.model_validate(data).data:
                whole = await self._with_every_track(album)
                if whole is None:
                    unanswered.add(album.id)
                else:
                    found[album.id] = whole
        return BatchAnswers(found, frozenset(unanswered))

    async def _with_every_track(self, album: AppleMusicAlbum) -> AppleMusicAlbum | None:
        """The album with the later pages of its tracks. None: one did not arrive."""
        page = album.relationships.tracks
        tracks = list(page.data)
        while page.next is not None:
            data = await self._api_call(
                "get_apple_album_tracks", self._get_from_catalog, page.next
            )
            if data is None:
                return None
            page = AppleMusicAlbumTracks.model_validate(data)
            if not page.data:
                return None
            tracks.extend(page.data)
        relationships = album.relationships.model_copy(
            update={"tracks": AppleMusicAlbumTracks(data=tracks)}
        )
        return album.model_copy(update={"relationships": relationships})

    async def _get_from_catalog(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> JsonDict:
        """Pure implementation without retry logic. It needs no user token."""
        response = await self._client.get(path, params=params)
        await self._raise_if_auth_rejected(response)
        _ = response.raise_for_status()
        return parse_json_response(response)

    # -------------------------------------------------------------------------
    # Recently played
    # -------------------------------------------------------------------------

    async def get_recently_played(
        self, offset: int = 0
    ) -> AppleMusicRecentlyPlayedResponse | None:
        """Fetch one page of the user's recently-played songs (requires MUT).

        Fixed page size of 30 (the endpoint maximum); callers page via
        ``offset`` and the response's ``next`` cursor.
        """
        data = await self._api_call(
            "get_apple_recently_played",
            self._get_as_user,
            "/v1/me/recent/played/tracks",
            {"types": "songs", "limit": RECENTLY_PLAYED_LIMIT, "offset": offset},
        )
        return AppleMusicRecentlyPlayedResponse.model_validate(data) if data else None

    # -------------------------------------------------------------------------
    # Library playlists
    # -------------------------------------------------------------------------

    async def get_library_playlists(
        self, language: str | None = None
    ) -> list[AppleMusicLibraryPlaylist] | None:
        """Fetch every playlist in the user's library, in the order of the names.

        ``language`` is a tag that the storefront supports. Without one the names
        are in the storefront's own language. ``None``: Apple gave no answer.
        """
        in_language = {} if language is None else {"l": language}
        playlists: list[AppleMusicLibraryPlaylist] = []
        path: str | None = _PLAYLISTS_PATH
        while path is not None:
            data = await self._api_call(
                "get_apple_library_playlists",
                self._get_as_user,
                httpx2.URL(path).copy_merge_params(in_language),
            )
            if data is None:
                return None
            page = AppleMusicLibraryPlaylistsResponse.model_validate(data)
            for raw in page.data:
                try:
                    playlists.append(AppleMusicLibraryPlaylist.model_validate(raw))
                except ValidationError as error:
                    logger.warning("A playlist can't be read", error=str(error))
            if page.next is not None and not page.data:
                return None
            path = page.next
        return playlists

    async def get_library_playlist(
        self, playlist_id: str
    ) -> AppleMusicLibraryPlaylist | None:
        """Fetch one playlist of the user's library, without its songs.

        ``None``: Apple gave no answer.

        Raises:
            PlaylistAccessRefusedError: If the library has no such playlist.
        """
        data = await self._api_call(
            "get_apple_library_playlist",
            self._get_library_playlist_impl,
            playlist_id,
        )
        if data is None:
            return None
        found = AppleMusicLibraryPlaylistResponse.model_validate(data).data
        if not found:
            raise PlaylistAccessRefusedError(service_label(APPLE_SERVICE), playlist_id)
        return found[0]

    async def _get_library_playlist_impl(self, playlist_id: str) -> JsonDict:
        """Pure implementation without retry logic."""
        return await self._get_as_user(
            f"{_PLAYLISTS_PATH}/{playlist_id}", absent=_NOT_FOUND
        )

    async def create_library_playlist(
        self, name: str, description: str, *, public: bool
    ) -> AppleMusicCreatedPlaylist:
        """Create an empty playlist in the user's library.

        Nothing can make it public later.

        Raises:
            httpx2.HTTPError: If Apple refused it or gave no answer.
            ValueError: If Apple made one and its answer can't be read.
        """
        attributes: JsonDict = {"name": name}
        if description:
            attributes["description"] = description
        if public:
            attributes["isPublic"] = True
        response = await self._api_call(
            "create_apple_playlist",
            self._post_as_user,
            _PLAYLISTS_PATH,
            {"attributes": attributes},
            suppress=(),
            repeat=False,
        )
        made = AppleMusicCreatedPlaylistResponse.model_validate(
            response and parse_json_response(response)
        )
        return made.data[0]

    async def add_to_library_playlist(
        self, playlist_id: str, song_ids: Sequence[str]
    ) -> None:
        """Add catalog songs at the end of a playlist, in the order given.

        Raises:
            httpx2.HTTPError: If Apple refused them or gave no answer.
        """
        _ = await self._api_call(
            "add_to_apple_playlist",
            self._post_as_user,
            f"{_PLAYLISTS_PATH}/{playlist_id}/tracks",
            {"data": [{"id": song_id, "type": "songs"} for song_id in song_ids]},
            suppress=(),
            repeat=False,
        )

    async def _post_as_user(
        self, path: str, body: Mapping[str, object]
    ) -> httpx2.Response:
        """Pure implementation without retry logic."""
        response = await self._client.post(
            path, json=body, headers=await self._music_user_headers()
        )
        # It can fail to find out why Apple refused. It is a refusal all the same,
        # so nothing was written.
        with contextlib.suppress(ServiceUnavailableError):
            await self._raise_if_auth_rejected(response)
        return response.raise_for_status()

    async def get_playlist_tracks(
        self, playlist_id: str, cursor: str | None = None
    ) -> AppleMusicPlaylistTracksResponse | None:
        """Fetch one page of a library playlist. The cursor is Apple's ``next``.

        A playlist without a song can answer 404 instead of an empty page.
        ``None``: Apple gave no answer.
        """
        path = cursor or f"{_PLAYLISTS_PATH}/{playlist_id}/tracks"
        data = await self._api_call(
            "get_apple_playlist_tracks",
            self._get_playlist_tracks_impl,
            httpx2.URL(path).copy_merge_params({"limit": PLAYLIST_TRACKS_LIMIT}),
            cursor is None,
        )
        if data is None:
            return None
        return AppleMusicPlaylistTracksResponse.model_validate(data)

    async def _get_playlist_tracks_impl(
        self, url: httpx2.URL, is_first: bool
    ) -> JsonDict:
        """Pure implementation without retry logic."""
        return await self._get_as_user(url, absent=_NOT_FOUND if is_first else None)

    # -------------------------------------------------------------------------
    # Ratings
    # -------------------------------------------------------------------------

    async def get_song_ratings(self, ids: Sequence[str]) -> dict[str, int | None]:
        """What the user said about catalog songs, by id: 1 likes, -1 dislikes.

        ``None`` is a song without a rating. One whose request failed is left out.
        A 404 for several songs doesn't say which one it means, so each is asked
        about alone.
        """
        ratings: dict[str, int | None] = {}
        for chunk in batched(ids, RATINGS_CHUNK_SIZE, strict=False):
            data = await self._api_call(
                "get_apple_song_ratings", self._get_song_ratings_impl, chunk
            )
            if data is None:
                continue
            if data is _NOT_FOUND and len(chunk) > 1:
                for song_id in chunk:
                    ratings |= await self.get_song_ratings([song_id])
                continue
            answer = AppleMusicRatingsResponse.model_validate(data)
            ratings |= dict.fromkeys(chunk)
            ratings |= {rating.id: rating.attributes.value for rating in answer.data}
        return ratings

    async def _get_song_ratings_impl(self, ids: Sequence[str]) -> JsonDict:
        """Pure implementation without retry logic."""
        return await self._get_as_user(
            "/v1/me/ratings/songs", {"ids": ",".join(ids)}, absent=_NOT_FOUND
        )

    async def like_song(self, song_id: str) -> None:
        """Rate a catalog song with 1, which is its heart in the Apple Music app.

        Apple also adds the song to the user's library.

        Raises:
            httpx2.HTTPError: If Apple refused the rating or gave no answer.
            ServiceUnavailableError: If Apple refused it and didn't say why.
        """
        _ = await self._api_call(
            "like_apple_song", self._like_song_impl, song_id, suppress=()
        )

    async def unlike_song(self, song_id: str) -> None:
        """Delete the user's rating of a catalog song, a like or a dislike.

        The song stays in the user's library.

        Raises:
            httpx2.HTTPError: If Apple refused it or gave no answer.
            ServiceUnavailableError: If Apple refused it and didn't say why.
        """
        _ = await self._api_call(
            "unlike_apple_song",
            self._unlike_song_impl,
            song_id,
            suppress=(),
            repeat=False,
        )

    async def _unlike_song_impl(self, song_id: str) -> None:
        """Pure implementation without retry logic."""
        response = await self._client.delete(
            f"/v1/me/ratings/songs/{song_id}", headers=await self._music_user_headers()
        )
        await self._raise_if_auth_rejected(response)
        _ = response.raise_for_status()

    async def _like_song_impl(self, song_id: str) -> None:
        """Pure implementation without retry logic."""
        response = await self._client.put(
            f"/v1/me/ratings/songs/{song_id}",
            json={"type": "rating", "attributes": {"value": 1}},
            headers=await self._music_user_headers(),
        )
        await self._raise_if_auth_rejected(response)
        _ = response.raise_for_status()
