"""Tests for SpotifyTokenManager with injected TokenStorage."""

from collections.abc import Generator
from contextlib import contextmanager
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest

from src.domain.exceptions import SpotifyReauthRequiredError
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.spotify.auth import SpotifyTokenManager

_UID = "test-user"


def _make_token(*, expired: bool = False) -> StoredToken:
    """Create a test token, optionally expired."""
    expires_at = int(time.time()) + (3600 if not expired else -600)
    return StoredToken(
        access_token="access-123",
        refresh_token="refresh-456",
        token_type="Bearer",
        expires_in=3600,
        expires_at=expires_at,
        scope="playlist-read-private",
    )


def _token_endpoint_response(
    status_code: int, json_body: object = None
) -> httpx2.Response:
    """A real response from POST /api/token."""
    request = httpx2.Request("POST", "https://accounts.spotify.com/api/token")
    return httpx2.Response(status_code, json=json_body, request=request)


@contextmanager
def _token_endpoint(response: httpx2.Response) -> Generator[AsyncMock]:
    """Stub the accounts-service client; yields its ``post`` mock."""
    with patch(
        "src.infrastructure.connectors.spotify.auth.make_spotify_auth_client"
    ) as make_client:
        post = AsyncMock(return_value=response)
        make_client.return_value.__aenter__.return_value.post = post
        yield post


_REFRESHED = {"access_token": "access-NEW", "token_type": "Bearer", "expires_in": 3600}
_INVALID_GRANT = {
    "error": "invalid_grant",
    "error_description": "Refresh token revoked",
}


class TestSpotifyTokenManager:
    """Tests for SpotifyTokenManager with mock TokenStorage."""

    @pytest.fixture
    def mock_storage(self):
        storage = AsyncMock()
        storage.load_token = AsyncMock(return_value=None)
        storage.save_token = AsyncMock()
        storage.delete_token = AsyncMock()
        return storage

    @pytest.fixture
    def manager(self, mock_storage):
        return SpotifyTokenManager(storage=mock_storage, user_id=_UID)

    async def test_get_valid_token_loads_from_storage(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """First call should load from storage."""
        mock_storage.load_token.return_value = _make_token()

        token = await manager.get_valid_token()

        assert token == "access-123"
        mock_storage.load_token.assert_called_once_with("spotify", _UID)

    async def test_get_valid_token_caches_in_memory(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """Second call should use in-memory cache, not hit storage again."""
        mock_storage.load_token.return_value = _make_token()

        first = await manager.get_valid_token()
        second = await manager.get_valid_token()

        assert (first, second) == ("access-123", "access-123")
        mock_storage.load_token.assert_awaited_once_with("spotify", _UID)

    async def test_refreshes_expired_token(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """Expired token is refreshed with its refresh token, and the result saved."""
        mock_storage.load_token.return_value = _make_token(expired=True)

        with _token_endpoint(_token_endpoint_response(200, _REFRESHED)) as post:
            token = await manager.get_valid_token()

        assert token == "access-NEW"
        assert post.await_args.kwargs["data"] == {
            "grant_type": "refresh_token",
            "refresh_token": "refresh-456",
        }
        mock_storage.save_token.assert_awaited_once()
        service, user_id, saved = mock_storage.save_token.await_args.args
        assert (service, user_id) == ("spotify", _UID)
        assert saved["access_token"] == "access-NEW"
        assert saved["refresh_token"] == "refresh-456"

    async def test_try_silent_refresh_returns_none_when_no_token(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """try_silent_refresh returns None when no stored token exists."""
        mock_storage.load_token.return_value = None

        result = await manager.try_silent_refresh()
        assert result is None

    async def test_get_valid_token_raises_when_no_token_instead_of_browser_auth(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """Server-safe: with no stored token, get_valid_token raises rather than
        launching the blocking browser OAuth flow inside the FastAPI worker."""
        from src.domain.exceptions import SpotifyAuthRequiredError

        mock_storage.load_token.return_value = None

        with pytest.raises(SpotifyAuthRequiredError):
            await manager.get_valid_token()

    async def test_try_silent_refresh_returns_valid_token(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """try_silent_refresh returns cached token when not expired."""
        valid = _make_token()
        mock_storage.load_token.return_value = valid

        result = await manager.try_silent_refresh()
        assert result is not None
        assert result["access_token"] == "access-123"

    async def test_force_refresh_saves_to_storage(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """force_refresh refreshes an unexpired token and persists the new one."""
        mock_storage.load_token.return_value = _make_token()

        with _token_endpoint(_token_endpoint_response(200, _REFRESHED)):
            token = await manager.force_refresh()

        assert token == "access-NEW"
        mock_storage.save_token.assert_awaited_once()
        service, user_id, saved = mock_storage.save_token.await_args.args
        assert (service, user_id) == ("spotify", _UID)
        assert saved["access_token"] == "access-NEW"

    async def test_force_refresh_raises_when_no_token(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ):
        """force_refresh raises RuntimeError when no token exists."""
        mock_storage.load_token.return_value = None

        with pytest.raises(RuntimeError, match="No refresh token available"):
            await manager.force_refresh()


class TestRefreshPreservesGrant:
    """A refresh response must never look like the user revoked their grant.

    Spotify omits fields it considers unchanged, and the response is persisted
    verbatim. ``refresh_token`` was already carried forward on omission;
    ``scope`` was not, so a refresh could silently blank the stored grant — after
    which every scope check reads "nothing granted" and the user is told to
    reconnect, and the scope-gated routes 409, while their authorization is
    entirely intact.
    """

    @pytest.fixture
    def manager(self):
        return SpotifyTokenManager(storage=AsyncMock(), user_id=_UID)

    async def _refresh_with(
        self,
        manager: SpotifyTokenManager,
        response: dict[str, object],
        *,
        preset_token_info: bool = True,
    ) -> StoredToken:
        if preset_token_info:
            manager._token_info = _make_token()
        with (
            patch(
                "src.infrastructure.connectors.spotify.auth.make_spotify_auth_client"
            ) as mock_client,
            patch(
                "src.infrastructure.connectors.spotify.auth.parse_json_response",
                return_value=dict(response),
            ),
        ):
            # MagicMock response, not AsyncMock: the production code calls
            # `response.raise_for_status()` synchronously, and an AsyncMock would
            # hand back an un-awaited coroutine instead.
            mock_client.return_value.__aenter__.return_value.post = AsyncMock(
                return_value=MagicMock()
            )
            return await manager._refresh_token("refresh-456")

    async def test_omitted_scope_carries_the_previous_grant_forward(
        self, manager: SpotifyTokenManager
    ) -> None:
        refreshed = await self._refresh_with(
            manager, {"access_token": "new-access", "expires_in": 3600}
        )
        assert refreshed["scope"] == "playlist-read-private"

    async def test_returned_scope_wins_over_the_previous_grant(
        self, manager: SpotifyTokenManager
    ) -> None:
        # A genuinely changed grant must not be masked by the carry-forward.
        refreshed = await self._refresh_with(
            manager,
            {
                "access_token": "new-access",
                "expires_in": 3600,
                "scope": "playlist-read-private user-read-recently-played",
            },
        )
        assert refreshed["scope"] == "playlist-read-private user-read-recently-played"

    async def test_omitted_refresh_token_is_still_preserved(
        self, manager: SpotifyTokenManager
    ) -> None:
        refreshed = await self._refresh_with(
            manager, {"access_token": "new-access", "expires_in": 3600}
        )
        assert refreshed["refresh_token"] == "refresh-456"

    async def test_refresh_preserves_account_name(
        self, manager: SpotifyTokenManager
    ) -> None:
        # account_name is mixd's cached profile field, never part of Spotify's
        # token response — a silent refresh must carry it forward, not null
        # the connector card's display name until the next /me backfill.
        manager._token_info = _make_token()
        manager._token_info["account_name"] = "Cached Name"
        refreshed = await self._refresh_with(
            manager,
            {"access_token": "new-access", "expires_in": 3600},
            preset_token_info=False,
        )
        assert refreshed["account_name"] == "Cached Name"

    async def test_refresh_preserves_prior_extra_data_verbatim(
        self, manager: SpotifyTokenManager
    ) -> None:
        # authorized_at marks the ORIGINAL grant time — Spotify's 6-month
        # refresh-token window counts from it and a refresh does not extend
        # it, so a refresh must never restamp or drop it.
        manager._token_info = _make_token()
        manager._token_info["extra_data"] = {"authorized_at": 1_700_000_000}
        refreshed = await self._refresh_with(
            manager,
            {"access_token": "new-access", "expires_in": 3600},
            preset_token_info=False,
        )
        assert refreshed["extra_data"] == {"authorized_at": 1_700_000_000}


def _make_refresh_response(status_code: int, json_body: object = None) -> MagicMock:
    """A MagicMock standing in for the httpx2 refresh-POST response.

    MagicMock, not AsyncMock: production code calls ``raise_for_status()``
    and ``json()`` synchronously.
    """
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = json_body
    if status_code >= 400:
        response.raise_for_status.side_effect = httpx2.HTTPStatusError(
            f"HTTP {status_code}",
            request=MagicMock(),
            response=response,
        )
    return response


class TestInvalidGrantOnRefresh:
    """HTTP 400 ``invalid_grant`` on the refresh POST is Spotify's expired/
    revoked refresh grant (6-month window from original authorization). The
    dead token can never succeed again: it is deleted at the detection site
    and ``SpotifyReauthRequiredError`` raised. Every other failure keeps the
    plain HTTPStatusError path — no deletion.
    """

    @pytest.fixture
    def mock_storage(self) -> AsyncMock:
        storage = AsyncMock()
        storage.load_token = AsyncMock(return_value=None)
        storage.save_token = AsyncMock()
        storage.delete_token = AsyncMock()
        return storage

    @pytest.fixture
    def manager(self, mock_storage: AsyncMock) -> SpotifyTokenManager:
        return SpotifyTokenManager(storage=mock_storage, user_id=_UID)

    async def _refresh_against(
        self, manager: SpotifyTokenManager, response: MagicMock
    ) -> StoredToken:
        with patch(
            "src.infrastructure.connectors.spotify.auth.make_spotify_auth_client"
        ) as mock_client:
            mock_client.return_value.__aenter__.return_value.post = AsyncMock(
                return_value=response
            )
            return await manager._refresh_token("refresh-456")

    async def test_invalid_grant_deletes_token_and_raises_reauth(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        manager._token_info = _make_token(expired=True)
        # The stored token still carries the refresh token that just failed —
        # the delete-if-unchanged guard must let the deletion through.
        mock_storage.load_token.return_value = _make_token(expired=True)
        response = _make_refresh_response(400, {"error": "invalid_grant"})

        with pytest.raises(SpotifyReauthRequiredError):
            await self._refresh_against(manager, response)

        mock_storage.delete_token.assert_awaited_once_with("spotify", _UID)
        assert manager._token_info is None

    async def test_invalid_grant_skips_deletion_when_stored_token_rotated(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        """A stale manager must not delete a NEWER grant: if the stored
        refresh token no longer matches the one that failed, another
        connect/refresh landed in between — skip the delete, still raise."""
        manager._token_info = _make_token(expired=True)
        rotated = _make_token()
        rotated["refresh_token"] = "refresh-NEWER"
        mock_storage.load_token.return_value = rotated
        response = _make_refresh_response(400, {"error": "invalid_grant"})

        with pytest.raises(SpotifyReauthRequiredError):
            await self._refresh_against(manager, response)

        mock_storage.delete_token.assert_not_awaited()
        assert manager._token_info is None

    async def test_invalid_grant_skips_deletion_when_no_token_stored(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        manager._token_info = _make_token(expired=True)
        mock_storage.load_token.return_value = None
        response = _make_refresh_response(400, {"error": "invalid_grant"})

        with pytest.raises(SpotifyReauthRequiredError):
            await self._refresh_against(manager, response)

        mock_storage.delete_token.assert_not_awaited()

    async def test_other_400_body_raises_http_error_without_deletion(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        response = _make_refresh_response(400, {"error": "invalid_client"})

        with pytest.raises(httpx2.HTTPStatusError):
            await self._refresh_against(manager, response)

        mock_storage.delete_token.assert_not_awaited()

    async def test_500_raises_http_error_without_deletion(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        response = _make_refresh_response(500, {"error": "server_error"})

        with pytest.raises(httpx2.HTTPStatusError):
            await self._refresh_against(manager, response)

        mock_storage.delete_token.assert_not_awaited()

    async def test_unparseable_400_body_raises_http_error_without_deletion(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        response = _make_refresh_response(400)
        response.json.side_effect = ValueError("not json")

        with pytest.raises(httpx2.HTTPStatusError):
            await self._refresh_against(manager, response)

        mock_storage.delete_token.assert_not_awaited()

    async def test_try_silent_refresh_propagates_reauth_error(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        # Every other failure stays swallowed-to-None (server-safe), but the
        # reauth signal must reach the status probe.
        mock_storage.load_token.return_value = _make_token(expired=True)

        with (
            _token_endpoint(_token_endpoint_response(400, _INVALID_GRANT)),
            pytest.raises(SpotifyReauthRequiredError),
        ):
            await manager.try_silent_refresh()

    async def test_try_silent_refresh_still_swallows_other_errors(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        mock_storage.load_token.return_value = _make_token(expired=True)

        with _token_endpoint(_token_endpoint_response(500, {"error": "server_error"})):
            assert await manager.try_silent_refresh() is None

        mock_storage.save_token.assert_not_awaited()

    async def test_force_refresh_propagates_reauth_error(
        self, manager: SpotifyTokenManager, mock_storage: AsyncMock
    ) -> None:
        mock_storage.load_token.return_value = _make_token()

        with (
            _token_endpoint(_token_endpoint_response(400, _INVALID_GRANT)),
            pytest.raises(SpotifyReauthRequiredError),
        ):
            await manager.force_refresh()


class TestAuthorizedAtStamp:
    """``extra_data["authorized_at"]`` records the original grant time —
    the only anchor for Spotify's 6-month refresh-token expiry window.
    """

    async def test_exchange_code_stamps_authorized_at(self) -> None:
        manager = SpotifyTokenManager(storage=AsyncMock(), user_id=_UID)
        response = MagicMock()
        response.status_code = 200
        with (
            patch(
                "src.infrastructure.connectors.spotify.auth.make_spotify_auth_client"
            ) as mock_client,
            patch(
                "src.infrastructure.connectors.spotify.auth.parse_json_response",
                return_value={
                    "access_token": "access-123",
                    "refresh_token": "refresh-456",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": "playlist-read-private",
                },
            ),
        ):
            mock_client.return_value.__aenter__.return_value.post = AsyncMock(
                return_value=response
            )
            with patch(
                "src.infrastructure.connectors.spotify.auth.time.time",
                return_value=1_750_000_000.4,
            ):
                token_info = await manager.exchange_code("auth-code")

        assert token_info["extra_data"] == {"authorized_at": 1_750_000_000}
        assert token_info["expires_at"] == 1_750_003_600
