"""MusicBrainz API client — native async httpx2 wrapper.

Provides a thin wrapper around the MusicBrainz JSON API with:
- Process-wide pacing via the shared ``ConnectorRateLimiter``
  (``settings.api.musicbrainz.rate_limit``, the documented 1 req/s policy),
  applied by ``BaseAPIClient._api_call``
- Centralized retry policy via tenacity
- ISRC lookup via dedicated ``/isrc/{isrc}`` endpoint
- Recording search via Lucene query syntax
- Artist, release and release-group search, every page of it
- Which artists the pages of another service are linked to

No authentication required — MusicBrainz read-only endpoints are public.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from http import HTTPStatus
from typing import ClassVar, Final, override

from attrs import define, field
import httpx2
from pydantic import BaseModel
from tenacity import AsyncRetrying

from src.config import get_logger, settings
from src.domain.entities.shared import JsonDict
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
    MusicBrainzPage,
    MusicBrainzRecording,
    MusicBrainzRelease,
    MusicBrainzReleaseGroup,
)

logger = get_logger(__name__).bind(service="musicbrainz_client")

# The most hits that MusicBrainz puts on one page of a search.
_SEARCH_PAGE_SIZE: Final = 100

_MAX_SEARCH_PAGES: Final = 5

# Lucene syntax characters that would otherwise turn a name into an operator.
# Quotes and backslashes are the two that appear in real artist names.
_LUCENE_ESCAPES: Final[Mapping[str, str]] = {"\\": "\\\\", '"': '\\"'}


class SearchTooBroadError(Exception):
    """A search for several things at once has more hits than are read."""


def escape_lucene(value: str) -> str:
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

    # ── Artists ──────────────────────────────────────────────────────────

    async def search_artists(
        self, query: str, *, one_question: bool = False
    ) -> list[MusicBrainzArtist]:
        """Every artist that a Lucene query matches, best first."""
        return await self._search_all(
            "/artist", "artists", query, MusicBrainzArtist, one_question=one_question
        )

    async def get_pages(self, urls: Sequence[str]) -> list[MusicBrainzPage]:
        """The artists linked to each page of another service, 100 pages at most.

        A page that MusicBrainz has no link to is left out.
        """
        answer = await self._answered("musicbrainz_get_pages", self._pages_impl, urls)
        if not answer:
            return []
        # One known page comes alone, several in a list.
        pages = answer.get("urls", [answer])
        if not isinstance(pages, list):
            return []
        return [MusicBrainzPage.model_validate(p) for p in pages if isinstance(p, dict)]

    async def _pages_impl(self, urls: Sequence[str]) -> JsonDict:
        """One GET /url, with a ``resource`` for each page."""
        response = await self._client.get(
            "/url", params={"resource": list(urls), "inc": "artist-rels"}
        )
        response.raise_for_status()
        return parse_json_response(response)

    # ── Release and Release-Group Search ─────────────────────────────────

    async def search_releases(
        self, query: str, *, one_question: bool = False
    ) -> list[MusicBrainzRelease]:
        """Every release that a Lucene query matches, best first."""
        return await self._search_all(
            "/release",
            "releases",
            query,
            MusicBrainzRelease,
            one_question=one_question,
        )

    async def search_release_groups(
        self, query: str, *, one_question: bool = False
    ) -> list[MusicBrainzReleaseGroup]:
        """Every release group that a Lucene query matches, best first."""
        return await self._search_all(
            "/release-group",
            "release-groups",
            query,
            MusicBrainzReleaseGroup,
            one_question=one_question,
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

    async def _search_all[ModelT: BaseModel](
        self,
        path: str,
        key: str,
        query: str,
        model: type[ModelT],
        *,
        one_question: bool,
    ) -> list[ModelT]:
        """Every page of one Lucene search. A tie only shows when all are read.

        Raises :class:`SearchTooBroadError` when the hits are more than
        ``_MAX_SEARCH_PAGES`` hold. The best hits of ``one_question`` come
        first, so there the rest is left out instead: it agrees least.
        """
        hits: list[ModelT] = []
        for page in range(_MAX_SEARCH_PAGES):
            answer = await self._answered(
                f"musicbrainz_search_{key}",
                self._search_page,
                path,
                query,
                page * _SEARCH_PAGE_SIZE,
            )
            found = answer.get(key) if answer else None
            if answer is None or not isinstance(found, list):
                break
            count = answer.get("count")
            if (
                not one_question
                and isinstance(count, int)
                and count > _MAX_SEARCH_PAGES * _SEARCH_PAGE_SIZE
            ):
                raise SearchTooBroadError(f"{count} {key}")
            hits += [
                model.model_validate(hit) for hit in found if isinstance(hit, dict)
            ]
            if len(found) < _SEARCH_PAGE_SIZE:
                break
        return hits

    async def _search_page(self, path: str, query: str, offset: int) -> JsonDict:
        """One page of a Lucene search, as MusicBrainz sent it."""
        response = await self._client.get(
            path,
            params={
                "query": query,
                "limit": str(_SEARCH_PAGE_SIZE),
                "offset": str(offset),
            },
        )
        response.raise_for_status()
        return parse_json_response(response)
