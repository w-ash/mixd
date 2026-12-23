"""MusicBrainz API client — native async httpx2 wrapper.

Provides a thin wrapper around the MusicBrainz JSON API with:
- Process-wide pacing via the shared ``ConnectorRateLimiter``
  (``settings.api.musicbrainz.rate_limit``, the documented 1 req/s policy),
  applied by ``BaseAPIClient._api_call``
- Centralized retry policy via tenacity
- ISRC lookup via dedicated ``/isrc/{isrc}`` endpoint
- Recording search via Lucene query syntax
- Artist search (``artist:`` OR ``alias:``) and artist lookup with
  ``inc=aliases+url-rels``
- Release-group search and lookup, for album identity

No authentication required — MusicBrainz read-only endpoints are public.
"""

from collections.abc import Awaitable, Callable, Mapping
from http import HTTPStatus
from typing import ClassVar, Final, override

from attrs import define, field
import httpx2
from pydantic import BaseModel
from tenacity import AsyncRetrying

from src.config import get_logger, settings
from src.domain.exceptions import ServiceUnavailableError
from src.infrastructure.connectors._shared.http_client import (
    make_musicbrainz_client,
    parse_json_response,
)
from src.infrastructure.connectors._shared.retry_policies import (
    RetryPolicyFactory,
)
from src.infrastructure.connectors.base import BaseAPIClient
from src.infrastructure.connectors.musicbrainz.models import (
    MusicBrainzArtist,
    MusicBrainzRecording,
    MusicBrainzRelease,
    MusicBrainzReleaseGroup,
)

logger = get_logger(__name__).bind(service="musicbrainz_client")

# Enough hits to disambiguate a colliding name (Justice, Jungle, Bob Moses and
# Tourist collide on every service) without paying for a long page at 1 req/s.
_ARTIST_SEARCH_LIMIT: Final = 5

# A tie only shows when both groups are on the page, and an artist can have an
# album, a single, and a live album under one title.
_RELEASE_GROUP_SEARCH_LIMIT: Final = 25

# Lucene syntax characters that would otherwise turn a name into an operator.
# Quotes and backslashes are the two that appear in real artist names.
_LUCENE_ESCAPES: Final[Mapping[str, str]] = {"\\": "\\\\", '"': '\\"'}


def _escape_lucene(value: str) -> str:
    """Make *value* safe inside a quoted Lucene phrase."""
    return "".join(_LUCENE_ESCAPES.get(char, char) for char in value)


@define(slots=True)
class MusicBrainzAPIClient(BaseAPIClient):
    """Pure MusicBrainz API client with centralized retry policy.

    Uses native httpx2 AsyncClient instead of musicbrainzngs, providing true
    async I/O and consistent httpx2 error types for classification. Pacing
    comes from the shared per-service rate limiter inside ``_api_call``.
    """

    _SUPPRESS_ERRORS: ClassVar[tuple[type[BaseException], ...]] = (
        httpx2.HTTPStatusError,
        httpx2.RequestError,
    )

    _client: httpx2.AsyncClient = field(init=False, repr=False)
    _retry_policy: AsyncRetrying = field(init=False, repr=False)

    def __attrs_post_init__(self) -> None:
        """Initialize httpx2 client and retry policy."""
        from src.infrastructure.connectors.musicbrainz.error_classifier import (
            MusicBrainzErrorClassifier,
        )

        self._client = make_musicbrainz_client()
        self._retry_policy = RetryPolicyFactory.for_service(
            "musicbrainz",
            MusicBrainzErrorClassifier(),
            settings.api.musicbrainz,
            include_httpx_errors=True,
        )

    @property
    def connector_name(self) -> str:
        """Service identifier for this connector."""
        return "musicbrainz"

    @override
    async def aclose(self) -> None:
        """Close the underlying httpx2 client."""
        await self._client.aclose()

    # ── ISRC Lookup ──────────────────────────────────────────────────────

    async def get_recording_by_isrc(self, isrc: str) -> MusicBrainzRecording | None:
        """Get the full recording (MBID, title, credits, length) by ISRC."""
        return await self._api_call(
            "musicbrainz_get_recording_by_isrc",
            self._get_recording_by_isrc_impl,
            isrc,
        )

    async def _get_recording_by_isrc_impl(
        self, isrc: str
    ) -> MusicBrainzRecording | None:
        """Look up ISRC via the dedicated /isrc/{isrc} endpoint.

        The response already carries title/artist-credit/length — return the
        validated recording so matching can score against real metadata
        instead of an empty payload. This resource answers 400 to
        ``inc=release-groups``, so it cannot state the album identity.
        """
        if not isrc:
            return None

        response = await self._client.get(
            f"/isrc/{isrc}",
            params={"inc": "artist-credits+releases"},
        )
        response.raise_for_status()
        data = parse_json_response(response)

        recordings_val = data.get("recordings")
        if not isinstance(recordings_val, list) or not recordings_val:
            logger.debug(f"No recording found for ISRC {isrc}")
            return None

        first = recordings_val[0]
        if isinstance(first, dict):
            recording = MusicBrainzRecording.model_validate(first)
            logger.debug(f"Found MBID {recording.id} for ISRC {isrc}")
            return recording

        logger.debug(f"No recording found for ISRC {isrc}")
        return None

    # ── Recording Search ─────────────────────────────────────────────────

    async def search_recording(
        self, artist: str, title: str
    ) -> MusicBrainzRecording | None:
        """Search for recording by artist and title."""
        return await self._api_call(
            "musicbrainz_search_recording",
            self._search_recording_impl,
            artist,
            title,
        )

    async def _search_recording_impl(
        self, artist: str, title: str
    ) -> MusicBrainzRecording | None:
        """Search via Lucene query on /recording endpoint."""
        if not artist or not title:
            return None

        query = f'recording:"{title}" AND artist:"{artist}"'
        response = await self._client.get(
            "/recording",
            params={"query": query, "limit": "1"},
        )
        response.raise_for_status()
        data = parse_json_response(response)

        recordings_val = data.get("recordings")
        if isinstance(recordings_val, list) and recordings_val:
            return MusicBrainzRecording.model_validate(recordings_val[0])
        return None

    # ── Artist Search and Lookup ─────────────────────────────────────────

    async def search_artist(
        self, name: str, *, limit: int = _ARTIST_SEARCH_LIMIT
    ) -> list[MusicBrainzArtist]:
        """Search for artists by name, ranked by MusicBrainz relevance.

        Returns an empty list when the search finds nothing or the request
        fails after retries — a caller cannot act on the difference, and an
        artist is never minted from a name search alone.
        """
        results = await self._api_call(
            "musicbrainz_search_artist",
            self._search_artist_impl,
            name,
            limit,
        )
        return results if results is not None else []

    async def _search_artist_impl(
        self, name: str, limit: int
    ) -> list[MusicBrainzArtist]:
        """Search via Lucene query on the /artist endpoint.

        The query covers ``artist:`` **and** ``alias:``. The fielded ``artist:``
        search alone ranks "Kanye West Tribute Band" above the renamed primary
        "Ye" and returns nothing at all for "STRFKR", whose only entry is an
        alias — both observed in the 51-artist census.
        """
        if not name:
            return []

        escaped = _escape_lucene(name)
        query = f'artist:"{escaped}" OR alias:"{escaped}"'
        return await self._search("/artist", "artists", query, limit, MusicBrainzArtist)

    async def get_artist(self, mbid: str) -> MusicBrainzArtist | None:
        """Get one artist by MBID with its aliases and external URL relations."""
        return await self._api_call(
            "musicbrainz_get_artist",
            self._get_artist_impl,
            mbid,
        )

    async def _get_artist_impl(self, mbid: str) -> MusicBrainzArtist | None:
        """Look up /artist/{mbid} with ``inc=aliases+url-rels``.

        One request carries both halves artist resolution needs: the alias
        names that feed the equivalence cache, and the url-rels that seed
        Spotify/Discogs/Apple/Tidal mappings.
        """
        if not mbid:
            return None

        return await self._lookup(
            f"/artist/{mbid}", "aliases+url-rels", MusicBrainzArtist
        )

    # ── Release-Group Search and Lookup ──────────────────────────────────

    async def search_release_group(
        self, title: str, artist: str
    ) -> list[MusicBrainzReleaseGroup]:
        """Search for release groups by title and artist, best first.

        Empty when nothing matches. A hit is a candidate only: the caller
        decides whether it agrees.
        """
        results = await self._answered(
            "musicbrainz_search_release_group",
            self._search_release_group_impl,
            title,
            artist,
        )
        return results if results is not None else []

    async def _search_release_group_impl(
        self, title: str, artist: str
    ) -> list[MusicBrainzReleaseGroup]:
        """Search via Lucene query on the /release-group endpoint."""
        if not title or not artist:
            return []

        query = (
            f'releasegroup:"{_escape_lucene(title)}"'
            f' AND artist:"{_escape_lucene(artist)}"'
        )
        return await self._search(
            "/release-group",
            "release-groups",
            query,
            _RELEASE_GROUP_SEARCH_LIMIT,
            MusicBrainzReleaseGroup,
        )

    async def get_release_group(self, mbid: str) -> MusicBrainzReleaseGroup | None:
        """Get one release group by MBID with its releases and external URLs."""
        return await self._answered(
            "musicbrainz_get_release_group",
            self._get_release_group_impl,
            mbid,
        )

    async def _get_release_group_impl(
        self, mbid: str
    ) -> MusicBrainzReleaseGroup | None:
        """Look up /release-group/{mbid}; only a lookup states ``url-rels``."""
        if not mbid:
            return None

        return await self._lookup(
            f"/release-group/{mbid}",
            "artist-credits+releases+url-rels",
            MusicBrainzReleaseGroup,
        )

    async def get_release(self, mbid: str) -> MusicBrainzRelease | None:
        """Get one release by MBID with the release group it belongs to."""
        return await self._answered(
            "musicbrainz_get_release", self._get_release_impl, mbid
        )

    async def _get_release_impl(self, mbid: str) -> MusicBrainzRelease | None:
        """Look up /release/{mbid} with ``inc=release-groups``."""
        if not mbid:
            return None

        return await self._lookup(
            f"/release/{mbid}", "artist-credits+release-groups", MusicBrainzRelease
        )

    # ── Shared request shapes ────────────────────────────────────────────

    async def _answered[T](
        self, operation: str, impl: Callable[..., Awaitable[T]], *args: object
    ) -> T | None:
        """One call whose None means that MusicBrainz knows no such entity.

        Raises :class:`ServiceUnavailableError` when MusicBrainz did not answer.
        A 400 is about this one question, so it is raised as it is.
        """
        try:
            return await self._api_call(operation, impl, *args, suppress=())
        except httpx2.HTTPStatusError as error:
            status = error.response.status_code
            if status == HTTPStatus.NOT_FOUND:
                return None
            if status == HTTPStatus.BAD_REQUEST:
                raise
            raise ServiceUnavailableError(
                f"MusicBrainz did not answer: HTTP {status}"
            ) from error
        except httpx2.RequestError as error:
            reason = str(error) or type(error).__name__
            raise ServiceUnavailableError(
                f"MusicBrainz did not answer: {reason}"
            ) from error

    async def _search[ModelT: BaseModel](
        self, path: str, key: str, query: str, limit: int, model: type[ModelT]
    ) -> list[ModelT]:
        """One Lucene search attempt; the hits are the array under ``key``."""
        response = await self._client.get(
            path, params={"query": query, "limit": str(limit)}
        )
        response.raise_for_status()
        hits = parse_json_response(response).get(key)
        if not isinstance(hits, list):
            return []
        return [model.model_validate(hit) for hit in hits if isinstance(hit, dict)]

    async def _lookup[ModelT: BaseModel](
        self, path: str, inc: str, model: type[ModelT]
    ) -> ModelT | None:
        """One lookup attempt; a body without an id is no entity."""
        response = await self._client.get(path, params={"inc": inc})
        response.raise_for_status()
        data = parse_json_response(response)
        if not data.get("id"):
            logger.debug(f"MusicBrainz has nothing at {path}")
            return None
        return model.model_validate(data)
