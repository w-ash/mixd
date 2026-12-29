"""Last.fm API client - Pure API wrapper using native httpx2 with JSON responses.

Provides a thin async wrapper around the Last.fm Web Services API using
httpx2.AsyncClient directly. All requests use JSON format (format=json param),
eliminating the XML parsing required by the previous pylast-based implementation.

Key components:
- LastFMAPIClient: API key + session-authenticated client
- Session key auth via auth.getMobileSession for write operations
- Centralized retry policy using tenacity
"""

import asyncio
from datetime import datetime
import hashlib
from typing import ClassVar, Final, cast, override
from urllib.parse import quote as _percent_encode

from attrs import define, field
import httpx2
from pydantic import ValidationError
from tenacity import AsyncRetrying

from src.config import get_logger, settings
from src.config.constants import BusinessLimits, LastFMConstants
from src.domain.entities.operations import Unset
from src.domain.entities.shared import JsonValue
from src.infrastructure.connectors._shared.connections import sign_in_required
from src.infrastructure.connectors._shared.http_client import parse_json_response
from src.infrastructure.connectors._shared.retry_policies import (
    RetryPolicyFactory,
)
from src.infrastructure.connectors._shared.token_storage import (
    SESSION_CREDENTIAL_KIND,
    StoredToken,
    TokenStorage,
)
from src.infrastructure.connectors.base import BaseAPIClient
from src.infrastructure.connectors.lastfm.conversions import LastFMTrackInfo
from src.infrastructure.connectors.lastfm.models import (
    LastFMAPIError,
    LastFMCorrectionsData,
    LastFMRecentTracksPage,
    LastFMTrackEntry,
    LastFMTrackInfoData,
)

# The user has revoked the session, or changed the password.
INVALID_SESSION_KEY: Final = "9"

logger = get_logger(__name__).bind(service="lastfm_client")


# Last.fm answers "no such track" as service error 6 on track.getInfo /
# track.getCorrection — the API responded; there is simply nothing to enrich.
# Any other escape from the retry policy (httpx2.RequestError,
# httpx2.HTTPStatusError, or a LastFMAPIError whose transient code exhausted
# its retries / whose auth code failed fast) is a failed CALL, not an answer,
# and the enrichment reads let it propagate so callers can retry later instead
# of minting junk from the degraded path (v0.10.2.9 F5).
TRACK_NOT_FOUND_ERROR_CODE: Final = "6"


class LastFMPartialFetchError(RuntimeError):
    """A recent-tracks page failed mid-pagination; the fetched span is incomplete.

    Raised instead of returning the rows gathered so far: a partial span is
    indistinguishable from a complete quiet one to the caller, and the play
    importer checkpoints past what it receives — a swallowed page failure
    would silently lose the rest of the window forever.
    """


def _refuses_session(response: httpx2.Response) -> bool:
    """Whether Last.fm says that the session key is dead, with any HTTP status."""
    try:
        return str(parse_json_response(response).get("error")) == INVALID_SESSION_KEY
    except ValueError, AttributeError:
        # Not JSON, or not an object: some other failure, which its status tells.
        return False


# -------------------------------------------------------------------------
# SIGNATURE HELPER
# -------------------------------------------------------------------------


def _sign_params(params: dict[str, str], api_secret: str) -> str:
    """Compute Last.fm API signature.

    Algorithm: md5(sorted_key_value_pairs_concatenated + api_secret)
    The "format" parameter is excluded per Last.fm API specification.

    Args:
        params: Request parameters (without "format" and "api_sig")
        api_secret: Last.fm API secret key

    Returns:
        Hex-encoded MD5 signature string
    """
    sorted_pairs = "".join(k + v for k, v in sorted(params.items()))
    return hashlib.md5(
        (sorted_pairs + api_secret).encode(), usedforsecurity=False
    ).hexdigest()


# -------------------------------------------------------------------------
# CLIENT
# -------------------------------------------------------------------------


def _default_user_id() -> str:
    """Read current user_id from ContextVar (deferred to avoid circular import)."""
    from src.infrastructure.persistence.database.user_context import (
        get_current_user_id_from_context,
    )

    return get_current_user_id_from_context()


def account_of(
    stored: StoredToken | None, user_id: str, *, own: str | None
) -> str | None:
    """The Last.fm account of a mixd user, if they have one.

    The connected account wins. ``own`` is the account in the server's settings. It
    stands in for the local user only: anybody else would get the owner's plays.
    """
    if stored is not None and (account := stored.get("account_name")):
        return account
    return (own or None) if user_id == BusinessLimits.DEFAULT_USER_ID else None


@define(slots=True)
class LastFMAPIClient(BaseAPIClient):
    """Last.fm API client using native httpx2 with JSON format.

    Reads track info, recent tracks, and love tracks via the Last.fm Web Services.
    Authenticated write operations use a session key obtained via auth.getMobileSession.

    Example:
        >>> client = LastFMAPIClient()
        >>> info = await client.get_track_info_comprehensive("Radiohead", "Creep")
    """

    _SUPPRESS_ERRORS: ClassVar[tuple[type[BaseException], ...]] = (
        LastFMAPIError,
        httpx2.HTTPStatusError,
        httpx2.RequestError,
    )

    api_key: str | None = field(default=None)
    api_secret: str | None = field(default=None)
    lastfm_username: str | None = field(default=None)
    user_id: str = field(factory=_default_user_id)
    _session_key: str | None = field(default=None, init=False, repr=False)
    _account: str | Unset | None = field(factory=Unset, init=False, repr=False)
    _session_lock: asyncio.Lock = field(factory=asyncio.Lock, init=False, repr=False)
    _retry_policy: AsyncRetrying = field(init=False, repr=False)
    _client: httpx2.AsyncClient = field(init=False, repr=False)
    _storage: TokenStorage = field(init=False, repr=False)

    def __attrs_post_init__(self) -> None:
        """Resolve credentials from settings, initialize retry policy, and create pooled client."""
        self.api_key = self.api_key or settings.credentials.lastfm_key
        self.api_secret = self.api_secret or (
            settings.credentials.lastfm_secret.get_secret_value()
            if settings.credentials.lastfm_secret
            else None
        )
        self.lastfm_username = (
            self.lastfm_username or settings.credentials.lastfm_username
        )

        if not self.api_key:
            logger.warning("Last.fm API key not provided")

        from src.infrastructure.connectors._shared.token_storage import (
            get_token_storage,
        )
        from src.infrastructure.connectors.lastfm.error_classifier import (
            LastFMErrorClassifier,
        )

        self._storage = get_token_storage()
        self._retry_policy = RetryPolicyFactory.for_service(
            "lastfm",
            LastFMErrorClassifier(),
            settings.api.lastfm,
            max_delay=settings.api.lastfm.retry_max_delay,
            service_error_types=(LastFMAPIError,),
        )
        from src.infrastructure.connectors._shared.http_client import make_lastfm_client

        self._client = make_lastfm_client()

    @override
    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    @property
    def is_configured(self) -> bool:
        """Check if client is properly configured with an API key."""
        return self.api_key is not None

    # -------------------------------------------------------------------------
    # CORE REQUEST BUILDER
    # -------------------------------------------------------------------------

    async def _api_request(
        self,
        method: str,
        params: dict[str, str] | None = None,
        authenticated: bool = False,
    ) -> dict[str, JsonValue]:
        """Make a Last.fm API call and return parsed JSON response.

        Read-only methods use GET with params in the URL query string, matching
        the Last.fm API documentation. Authenticated write operations use POST
        with a form-encoded body and an api_sig covering all parameters.

        Args:
            method: Last.fm API method (e.g. "track.getInfo", "track.love")
            params: Additional parameters for the request
            authenticated: If True, use POST with session key and api_sig

        Returns:
            Parsed JSON response dict

        Raises:
            LastFMAPIError: If the API returns {"error": N, ...} in the body
            httpx2.HTTPStatusError: On 4xx/5xx HTTP responses
            httpx2.RequestError: On network/connection failures
        """
        base_params: dict[str, str] = {
            "method": method,
            "api_key": self.api_key or "",
            "format": "json",
            **(params or {}),
        }

        if authenticated:
            sk = await self.get_session_key()
            base_params["sk"] = sk
            # api_sig excludes "format" per Last.fm API spec
            sig_params = {k: v for k, v in base_params.items() if k != "format"}
            base_params["api_sig"] = _sign_params(sig_params, self.api_secret or "")

        # Work around Last.fm's double URL decoding (see
        # https://support.last.fm/t/api-and-website-are-decoding-url-parameters-twice/116278).
        # Pre-encode values so httpx2 sends double-encoded params (%252B etc.)
        # that Last.fm correctly double-decodes back to the original characters.
        encoded_params = {
            k: _percent_encode(v, safe="") for k, v in base_params.items()
        }

        if authenticated:
            response = await self._client.post("/", data=encoded_params)
            if _refuses_session(response):
                self._session_key = None
                await self._storage.mark_rejected(
                    "lastfm", self.user_id, base_params["sk"]
                )
                raise sign_in_required("lastfm")
            _ = response.raise_for_status()
        else:
            # Read-only methods: GET with params in query string
            # Last.fm API documentation specifies GET for all read operations
            response = await self._client.get("/", params=encoded_params)
            _ = response.raise_for_status()

        # Last.fm returns errors as HTTP 200 with {"error": N, "message": "..."}
        data = parse_json_response(response)

        if "error" in data:
            error_code = data["error"]
            raise LastFMAPIError(
                int(error_code)
                if isinstance(error_code, int | float)
                else str(error_code),
                str(data.get("message", "")),
            )

        return data

    # -------------------------------------------------------------------------
    # SESSION KEY (WRITE AUTH)
    # -------------------------------------------------------------------------

    async def get_session_key(self) -> str:
        """Return a valid Last.fm session key, obtaining one if not yet cached.

        Resolution order:
        1. In-memory cache (fastest, within same process)
        2. Database/file storage (survives restarts)
        3. auth.getMobileSession (password-based, persists result to storage)

        Session keys are valid indefinitely per Last.fm API.

        Raises:
            ConnectorAuthRequiredError: If Last.fm refused the stored sign-in, or
                there is none. The password is the server owner's, so only the
                local user signs in with it, and never instead of a refused one.
            LastFMAPIError: If session key acquisition fails.
        """
        async with self._session_lock:
            if self._session_key is not None:
                return self._session_key

            # Check persistent storage (database or file)
            stored = await self._storage.load_token("lastfm", self.user_id)
            stored_key = stored.get("session_key") if stored else None
            if stored_key:
                self._session_key = stored_key
                logger.debug("Last.fm session key loaded from storage")
                return self._session_key
            if stored is not None:
                raise sign_in_required("lastfm")
            if (
                self.user_id != BusinessLimits.DEFAULT_USER_ID
                or self._missing_password_settings()
            ):
                raise sign_in_required("lastfm", "not_connected")
            return await self._sign_in_with_password()

    async def _users_account(self) -> str | None:
        """The account whose play counts belong to this client's user, read once."""
        async with self._session_lock:
            if isinstance(self._account, Unset):
                stored = await self._storage.load_token("lastfm", self.user_id)
                self._account = account_of(
                    stored, self.user_id, own=self.lastfm_username
                )
            return self._account

    async def sign_in_with_password(self) -> str:
        """Get and store a session key for the account in the server's settings.

        Raises:
            ValueError: If the settings hold no full account.
            LastFMAPIError: If Last.fm refuses it.
        """
        if missing := self._missing_password_settings():
            raise ValueError(
                f"A sign-in with a password needs {', '.join(missing)} in the settings"
            )
        async with self._session_lock:
            return await self._sign_in_with_password()

    def _missing_password_settings(self) -> list[str]:
        """The settings that a sign-in with a password needs and doesn't find."""
        needed = {
            "LASTFM_KEY": self.api_key,
            "LASTFM_SECRET": self.api_secret,
            "LASTFM_USERNAME": self.lastfm_username,
            "LASTFM_PASSWORD": settings.credentials.lastfm_password.get_secret_value(),
        }
        return [name for name, value in needed.items() if not value]

    async def _sign_in_with_password(self) -> str:
        """The request behind ``sign_in_with_password``. Runs under the lock."""
        api_key = self.api_key or ""
        username = self.lastfm_username or ""
        password = settings.credentials.lastfm_password.get_secret_value()
        # auth.getMobileSession signature: Last.fm mobile auth uses md5(username + md5(password))
        password_hash = hashlib.md5(
            password.encode(), usedforsecurity=False
        ).hexdigest()
        auth_token = hashlib.md5(
            (username + password_hash).encode(), usedforsecurity=False
        ).hexdigest()

        auth_params: dict[str, str] = {
            "method": "auth.getMobileSession",
            "username": username,
            "authToken": auth_token,
            "api_key": api_key,
        }
        api_sig = _sign_params(auth_params, self.api_secret or "")
        auth_params["api_sig"] = api_sig
        auth_params["format"] = "json"

        response = await self._client.post("/", data=auth_params)
        _ = response.raise_for_status()
        data = parse_json_response(response)

        if "error" in data:
            error_code = data["error"]
            raise LastFMAPIError(
                int(error_code)
                if isinstance(error_code, int | float)
                else str(error_code),
                str(data.get("message", "")),
            )

        session_node = data.get("session")
        if not isinstance(session_node, dict):
            raise TypeError("Last.fm auth response missing session object")
        session_key_val = session_node.get("key")
        if not isinstance(session_key_val, str) or not session_key_val:
            raise RuntimeError("Session key not available after authentication")
        self._session_key = session_key_val
        logger.debug("Last.fm session key obtained via mobile auth")

        # Persist to storage so it survives restarts
        await self._storage.save_token(
            "lastfm",
            self.user_id,
            {
                "session_key": self._session_key,
                "token_type": SESSION_CREDENTIAL_KIND,
                "account_name": username,
            },
        )

        return self._session_key

    async def exchange_web_auth_token(self, token: str) -> tuple[str, str]:
        """Exchange a Last.fm web auth token for a permanent session key.

        This is the ``auth.getSession`` flow — used after browser-based
        authorization where the user approves access on last.fm and is
        redirected back with a temporary token.

        Both the web callback route and the CLI ``connectors auth lastfm``
        command share this method to avoid duplicating the exchange logic.

        Args:
            token: Temporary token from the Last.fm web auth redirect.

        Returns:
            Tuple of (session_key, username).

        Raises:
            LastFMAPIError: If the API returns an error response.
            RuntimeError: If credentials are missing or response is malformed.
        """
        if not self.api_key or not self.api_secret:
            raise RuntimeError("Last.fm web auth requires api_key and api_secret")

        sig_params: dict[str, str] = {
            "method": "auth.getSession",
            "api_key": self.api_key,
            "token": token,
        }
        api_sig = _sign_params(sig_params, self.api_secret)
        request_params = {**sig_params, "api_sig": api_sig, "format": "json"}

        response = await self._client.get("/", params=request_params)
        _ = response.raise_for_status()
        data = parse_json_response(response)

        if "error" in data:
            error_code = data["error"]
            raise LastFMAPIError(
                int(error_code)
                if isinstance(error_code, int | float)
                else str(error_code),
                str(data.get("message", "")),
            )

        raw_session = data.get("session")
        if not isinstance(raw_session, dict):
            raise TypeError("Last.fm auth.getSession returned no session object")

        session_info = cast(dict[str, str], raw_session)
        session_key = str(session_info.get("key", ""))
        username = str(session_info.get("name", ""))

        if not session_key:
            raise RuntimeError("Last.fm auth.getSession returned no session key")

        return session_key, username

    # -------------------------------------------------------------------------
    # TRACK INFO API METHODS
    # -------------------------------------------------------------------------

    async def _api_request_or_none_if_not_found(
        self, method: str, params: dict[str, str]
    ) -> dict[str, JsonValue] | None:
        """One Last.fm read where "not found" is an answer, not a failure.

        Error 6 (``TRACK_NOT_FOUND_ERROR_CODE``) degrades to ``None`` — the
        API answered and has nothing. Every other exception propagates so the
        retry policy can retry transients and, on exhaustion, the caller sees
        the failure instead of a content-miss lookalike.
        """
        try:
            return await self._api_request(method, params)
        except LastFMAPIError as e:
            if e.status == TRACK_NOT_FOUND_ERROR_CODE:
                return None
            raise

    async def get_track_info_comprehensive(
        self, artist: str, title: str
    ) -> LastFMTrackInfo | None:
        """Get comprehensive track info in a single API call.

        Returns ``None`` ONLY when the API answered without usable data (track
        not found, or an unvalidatable body). Transport/outage failures —
        ``httpx2.RequestError``, ``httpx2.HTTPStatusError``, and
        ``LastFMAPIError`` codes other than "not found" after the retry policy
        gives up — RAISE (``suppress=()``): a caller minting data from the
        degraded path must be able to tell "no such track" from "Last.fm was
        down" (v0.10.2.9 F5).
        """
        return await self._api_call(
            "get_lastfm_track_info_comprehensive",
            self._get_track_info_comprehensive_impl,
            artist,
            title,
            suppress=(),
        )

    async def _get_track_info_comprehensive_impl(
        self, artist: str, title: str
    ) -> LastFMTrackInfo | None:
        """Pure implementation without retry logic."""
        if not self.is_configured:
            return None

        params: dict[str, str] = {"artist": artist, "track": title, "autocorrect": "1"}
        if account := await self._users_account():
            params["username"] = account

        data = await self._api_request_or_none_if_not_found("track.getInfo", params)
        if data is None:
            return None
        return _validate_track_info(data, has_user_data=account is not None)

    async def get_track_info_comprehensive_by_mbid(
        self, mbid: str
    ) -> LastFMTrackInfo | None:
        """Get comprehensive track info by MusicBrainz ID.

        ``None`` and errors mean what they do in ``get_track_info_comprehensive``.
        """
        return await self._api_call(
            "get_lastfm_track_info_by_mbid",
            self._get_track_info_comprehensive_by_mbid_impl,
            mbid,
            suppress=(),
        )

    async def _get_track_info_comprehensive_by_mbid_impl(
        self, mbid: str
    ) -> LastFMTrackInfo | None:
        """Pure implementation without retry logic."""
        if not self.is_configured or not mbid:
            return None

        params: dict[str, str] = {"mbid": mbid, "autocorrect": "1"}
        if account := await self._users_account():
            params["username"] = account

        data = await self._api_request_or_none_if_not_found("track.getInfo", params)
        if data is None:
            return None
        return _validate_track_info(data, has_user_data=account is not None)

    async def get_track_correction(
        self, artist: str, track: str
    ) -> tuple[str, str] | None:
        """Get Last.fm's autocorrected (track, artist) pair via track.getCorrection.

        Fallback used ONLY when track.getInfo enrichment fails or returns no
        data while minting a NEW connector track's identifier — getInfo's own
        ``autocorrect=1`` already yields corrected names in the common case,
        so this is a rarely-hit path.

        Returns:
            ``(corrected_track_name, corrected_artist_name)`` — track name
            first, matching the JSON's ``correction.track.{name, artist.name}``
            nesting order — or ``None`` when Last.fm has no correction on file
            (the submitted name is already canonical) or answers "not found".
            Transport/outage failures RAISE, same contract as
            ``get_track_info_comprehensive``.
        """
        return await self._api_call(
            "get_lastfm_track_correction",
            self._get_track_correction_impl,
            artist,
            track,
            suppress=(),
        )

    async def _get_track_correction_impl(
        self, artist: str, track: str
    ) -> tuple[str, str] | None:
        """Pure implementation without retry logic."""
        if not self.is_configured:
            return None

        data = await self._api_request_or_none_if_not_found(
            "track.getCorrection", {"artist": artist, "track": track}
        )
        if data is None:
            return None
        corrections_node = data.get("corrections")
        if not corrections_node:
            return None

        parsed = LastFMCorrectionsData.model_validate(corrections_node)
        if parsed.correction is None or not parsed.correction.track.name:
            return None

        return parsed.correction.track.name, parsed.correction.track.artist.name

    # -------------------------------------------------------------------------
    # TRACK LOVE (WRITE)
    # -------------------------------------------------------------------------

    async def love_track(self, artist: str, title: str) -> None:
        """Love a track for the user who is signed in.

        Raises:
            ConnectorAuthRequiredError: If the user has to sign in first.
            LastFMAPIError: If Last.fm refuses the track.
        """
        _ = await self._api_call(
            "lastfm_love_track", self._love_track_impl, artist, title, suppress=()
        )

    async def unlove_track(self, artist: str, title: str) -> None:
        """Take the love of a track back for the user who is signed in.

        Raises:
            ConnectorAuthRequiredError: If the user has to sign in first.
            LastFMAPIError: If Last.fm refuses the track.
        """
        _ = await self._api_call(
            "lastfm_unlove_track",
            self._unlove_track_impl,
            artist,
            title,
            suppress=(),
            repeat=False,
        )

    async def _unlove_track_impl(self, artist: str, title: str) -> None:
        """Pure implementation without retry logic."""
        _ = await self._api_request(
            "track.unlove",
            params={"artist": artist, "track": title},
            authenticated=True,
        )

    async def _love_track_impl(self, artist: str, title: str) -> None:
        """Pure implementation without retry logic."""
        _ = await self._api_request(
            "track.love",
            params={"artist": artist, "track": title},
            authenticated=True,
        )

    # -------------------------------------------------------------------------
    # RECENT TRACKS
    # -------------------------------------------------------------------------

    async def get_recent_tracks(
        self,
        username: str | None = None,
        limit: int = 200,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
    ) -> list[LastFMTrackEntry]:
        """Get recent tracks from Last.fm user.getRecentTracks API.

        Fetches multiple pages as needed to satisfy the requested total limit.
        Each page is individually retried on failure; a page that still fails
        raises :class:`LastFMPartialFetchError` rather than returning a
        silently partial span.

        Args:
            username: Last.fm username (defaults to configured username)
            limit: Total number of tracks to return (pagination handled automatically)
            from_time: Beginning timestamp (UTC)
            to_time: End timestamp (UTC)

        Returns:
            Validated LastFMTrackEntry objects, newest-first, up to `limit` entries.
        """
        if not self.is_configured:
            logger.error("Last.fm client not configured")
            return []

        user = username or self.lastfm_username
        if not user:
            logger.error("No Last.fm username provided")
            return []

        all_tracks: list[LastFMTrackEntry] = []
        page = 1
        total_pages = 1

        while page <= total_pages and len(all_tracks) < limit:
            result = await self._api_call(
                "get_lastfm_recent_tracks",
                self._get_recent_tracks_impl,
                user,
                page,
                from_time,
                to_time,
            )
            if result is None:
                # A suppressed page failure mid-pagination. Returning the rows
                # gathered so far would hand the importer a silently partial
                # span — which it would then checkpoint past, losing the tail
                # of the window forever. The gap must surface as a failure the
                # caller can retry, not as a short list it cannot tell apart
                # from a quiet week.
                raise LastFMPartialFetchError(
                    f"user.getRecentTracks page {page}/{total_pages} failed after "
                    f"retries with {len(all_tracks)} rows already fetched"
                )

            tracks, total_pages = result
            all_tracks.extend(tracks)
            if not tracks:  # Empty page → stop early
                break
            page += 1

        logger.info(f"Retrieved {len(all_tracks)} recent tracks ({page - 1} pages)")
        return all_tracks[:limit]

    async def get_oldest_tracks(self, username: str) -> list[LastFMTrackEntry]:
        """The last page of an account's scrobbles, which holds its first ones.

        Raises:
            LastFMPartialFetchError: If Last.fm doesn't answer. Without the start,
                a full import would silently leave out what is before it.
        """
        page = 1
        while True:
            result = await self._api_call(
                "get_lastfm_oldest_tracks",
                self._get_recent_tracks_impl,
                username,
                page,
            )
            if result is None:
                raise LastFMPartialFetchError(
                    f"user.getRecentTracks page {page} failed after retries"
                )
            tracks, last_page = result
            if page >= last_page:
                return tracks
            page = last_page

    async def _get_recent_tracks_impl(
        self,
        username: str | None = None,
        page: int = 1,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
    ) -> tuple[list[LastFMTrackEntry], int]:
        """Fetch ONE page from user.getRecentTracks. Returns (validated entries, total_pages)."""
        params: dict[str, str] = {
            "user": username or "",
            "limit": str(LastFMConstants.RECENT_TRACKS_PAGE_SIZE),
            "page": str(page),
            "extended": "1",  # loved status (userloved) + artist URL per track; no extra cost
        }
        if from_time:
            params["from"] = str(int(from_time.timestamp()))
        if to_time:
            params["to"] = str(int(to_time.timestamp()))

        data = await self._api_request("user.getRecentTracks", params)

        # A body with no recenttracks node is an unexpected shape, not an empty
        # page (a genuinely empty page still carries the node with zero tracks):
        # defaulting it to {} validated into an empty page and ended pagination
        # as success — the same silent truncation as the ValidationError below.
        node = data.get("recenttracks")
        if node is None:
            raise LastFMPartialFetchError(
                f"user.getRecentTracks page {page} returned no recenttracks node"
            )

        try:
            page_data = LastFMRecentTracksPage.model_validate(node)
        except ValidationError as e:
            # An unparseable page is a FAILED page, never an empty-success one:
            # returning ([], 1) here collapsed total_pages and ended pagination,
            # so the caller received pages 1..N-1 as a complete fetch — and the
            # importer checkpointed past the unfetched tail, losing it forever.
            raise LastFMPartialFetchError(
                f"user.getRecentTracks page {page} failed validation: {e}"
            ) from e

        return page_data.playable_tracks, page_data.total_pages


def _validate_track_info(
    data: dict[str, JsonValue], has_user_data: bool
) -> LastFMTrackInfo | None:
    """Validate a track.getInfo JSON response and convert to domain model.

    Uses LastFMTrackInfoData Pydantic model for boundary validation,
    then constructs the attrs domain model directly.

    Args:
        data: Parsed JSON response from track.getInfo
        has_user_data: Whether user-specific fields (playcount, loved) are expected

    Returns:
        LastFMTrackInfo domain model, or None if no track data present
    """
    track_node = data.get("track")
    if not track_node:
        return None

    validated = LastFMTrackInfoData.model_validate(track_node)
    return LastFMTrackInfo.from_track_info_response(
        validated, has_user_data=has_user_data
    )
