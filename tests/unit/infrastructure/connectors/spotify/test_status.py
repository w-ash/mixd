"""Unit tests for bringing Spotify's stored sign-in up to date.

``fetch_spotify_profile`` (v0.11.2 P S4): parses ``GET /me`` into
``(display_name, account_id)``. Development-mode payloads never carry
``email``/``country``/``product`` (removed 2026-05) — parsing must not
depend on them — and ``account_id`` (added 2026-05) may still be absent on
an older captured payload shape, in which case it resolves to ``None``
rather than raising. The fetch rides one pooled module-level client — built
lazily, reused across probes, closed by ``aclose_profile_client``.
"""

import asyncio
import time
from unittest.mock import AsyncMock, call, patch

import httpx2
import pytest

from src.domain.exceptions import ConnectorAuthRequiredError
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.spotify.auth import SpotifyTokenManager
import src.infrastructure.connectors.spotify.status as spotify_status
from src.infrastructure.connectors.spotify.status import (
    fetch_spotify_profile,
    refresh_sign_in,
)

_SVC = "src.infrastructure.connectors.spotify.status"

# Live-verified /me shape (2026-08-22 probe): email/country/product are
# absent in development mode; account_id is Spotify's designated key for
# external linkage (added 2026-05).
_LIVE_ME_PAYLOAD: dict[str, object] = {
    "account_id": "31l6exampleacct",
    "display_name": "Test User",
    "id": "spotifyuserid123",
    "external_urls": {"spotify": "https://open.spotify.com/user/spotifyuserid123"},
    "followers": {"href": None, "total": 0},
    "href": "https://api.spotify.com/v1/me",
    "images": [],
    "type": "user",
    "uri": "spotify:user:spotifyuserid123",
}


def _mock_me_client(payload: dict[str, object]) -> httpx2.AsyncClient:
    transport = httpx2.MockTransport(
        lambda _request: httpx2.Response(200, json=payload)
    )
    return httpx2.AsyncClient(transport=transport)


class TestFetchSpotifyProfile:
    async def test_parses_live_shaped_payload_without_email_country_product(
        self,
    ) -> None:
        with patch(
            f"{_SVC}._get_profile_client",
            return_value=_mock_me_client(_LIVE_ME_PAYLOAD),
        ):
            display_name, account_id = await fetch_spotify_profile("token")

        assert display_name == "Test User"
        assert account_id == "31l6exampleacct"

    async def test_missing_account_id_resolves_to_none(self) -> None:
        payload = {k: v for k, v in _LIVE_ME_PAYLOAD.items() if k != "account_id"}
        with patch(
            f"{_SVC}._get_profile_client", return_value=_mock_me_client(payload)
        ):
            display_name, account_id = await fetch_spotify_profile("token")

        assert display_name == "Test User"
        assert account_id is None

    async def test_http_failure_returns_both_none(self) -> None:
        transport = httpx2.MockTransport(
            lambda _request: httpx2.Response(500, json={"error": "boom"})
        )
        with patch(
            f"{_SVC}._get_profile_client",
            return_value=httpx2.AsyncClient(transport=transport),
        ):
            display_name, account_id = await fetch_spotify_profile("token")

        assert display_name is None
        assert account_id is None


class TestProfileClientLifecycle:
    """The pooled GET /me client: built lazily, reused across calls on the
    same event loop, rebuilt when the loop changes, closed (and reset) by
    ``aclose_profile_client`` on API shutdown."""

    async def test_client_is_built_lazily_and_reused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(spotify_status, "_profile_client", None)
        first = spotify_status._get_profile_client()
        try:
            assert spotify_status._get_profile_client() is first
        finally:
            await first.aclose()

    async def test_aclose_closes_and_resets(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(spotify_status, "_profile_client", None)
        client = spotify_status._get_profile_client()

        await spotify_status.aclose_profile_client()

        assert client.is_closed
        assert spotify_status._profile_client is None
        assert spotify_status._profile_client_loop is None

    async def test_closed_client_is_rebuilt_on_next_use(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A probe racing shutdown must get a fresh open client, never the
        # closed carcass.
        monkeypatch.setattr(spotify_status, "_profile_client", None)
        stale = spotify_status._get_profile_client()
        await stale.aclose()

        rebuilt = spotify_status._get_profile_client()
        try:
            assert rebuilt is not stale
            assert not rebuilt.is_closed
        finally:
            await rebuilt.aclose()

    def test_new_event_loop_gets_fresh_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A second in-process event loop (CLI action, per-user run_async
        # script) must get a fresh client — reusing the first loop's pool
        # would raise "Event loop is closed" on every fetch.
        monkeypatch.setattr(spotify_status, "_profile_client", None)
        monkeypatch.setattr(spotify_status, "_profile_client_loop", None)

        async def build() -> httpx2.AsyncClient:
            return spotify_status._get_profile_client()

        async def rebuild_and_close() -> httpx2.AsyncClient:
            rebuilt = spotify_status._get_profile_client()
            await rebuilt.aclose()
            return rebuilt

        first = asyncio.run(build())
        second = asyncio.run(rebuild_and_close())

        assert second is not first
        # The first-loop client is dropped, not closed — aclose() would have
        # to await on its dead loop.
        assert not first.is_closed
        # Never used, so no loop-bound connections: safe to close elsewhere.
        asyncio.run(first.aclose())


def make_storage(token: StoredToken | None) -> AsyncMock:
    storage = AsyncMock()
    storage.load_token = AsyncMock(return_value=token)
    storage.save_token = AsyncMock()
    return storage


def make_token(
    *, expires_at: int | None = None, scope: str | None = None
) -> StoredToken:
    token = StoredToken(
        access_token="access",
        refresh_token="refresh",
        expires_at=expires_at if expires_at is not None else int(time.time()) + 3600,
        account_name="testuser",
    )
    if scope is not None:
        token["scope"] = scope
    return token


class TestRefreshSignIn:
    """The card of an expired access token is the first to ask Spotify."""

    async def _refresh(
        self, token: StoredToken | None, outcome: AsyncMock
    ) -> AsyncMock:
        storage = make_storage(token)
        with (
            patch.object(SpotifyTokenManager, "try_silent_refresh", outcome),
            patch(
                f"{_SVC}.fetch_spotify_profile",
                AsyncMock(return_value=("Fresh Name", "acct-999")),
            ) as fetch,
        ):
            await refresh_sign_in("u1", storage)
        self.asked_for_profile = [c.args for c in fetch.await_args_list]
        return storage

    async def test_an_expired_token_is_refreshed_and_the_new_one_used(self) -> None:
        refreshed = AsyncMock(return_value={"access_token": "new", "expires_at": 1})

        await self._refresh(make_token(expires_at=int(time.time()) - 60), refreshed)

        refreshed.assert_awaited_once_with()
        assert self.asked_for_profile == [("new",)]

    @pytest.mark.parametrize(
        "outcome",
        [
            AsyncMock(side_effect=ConnectorAuthRequiredError("spotify")),
            AsyncMock(return_value=None),
        ],
        ids=["dead", "no answer"],
    )
    async def test_a_failed_refresh_breaks_no_card(self, outcome: AsyncMock) -> None:
        """A dead sign-in is marked by then; the card reads the mark."""
        await self._refresh(make_token(expires_at=int(time.time()) - 60), outcome)

        assert self.asked_for_profile == []

    @pytest.mark.parametrize(
        "token",
        [None, StoredToken(account_name="ash", extra_data={"reauth_required": True})],
        ids=["never signed in", "rejected"],
    )
    async def test_nothing_is_asked_without_a_sign_in_to_renew(
        self, token: StoredToken | None
    ) -> None:
        refresh = AsyncMock()

        await self._refresh(token, refresh)

        refresh.assert_not_awaited()
        assert self.asked_for_profile == []


class TestAccountIdBackfill:
    """The status probe writes ``extra_data.account_id`` back onto the stored
    token when it's missing — mirrors the Apple storefront best-effort
    write-back pattern. It only fetches when something is actually missing."""

    async def test_backfills_account_id_on_a_token_with_no_cached_name(self) -> None:
        token = StoredToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=int(time.time()) + 3600,
        )
        storage = make_storage(token)
        with patch(
            f"{_SVC}.fetch_spotify_profile",
            AsyncMock(return_value=("Fresh Name", "acct-999")),
        ):
            await refresh_sign_in("u1", storage)

        # Narrow write: only the delta travels, token columns untouched.
        storage.update_extra_data.assert_awaited_once_with(
            "spotify", "u1", {"account_id": "acct-999"}, account_name="Fresh Name"
        )
        storage.save_token.assert_not_awaited()

    async def test_backfills_account_id_when_name_already_cached(self) -> None:
        # A pre-v0.11.2 token already has account_name cached — only
        # account_id is missing from extra_data.
        token = StoredToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=int(time.time()) + 3600,
            account_name="testuser",
        )
        storage = make_storage(token)
        with patch(
            f"{_SVC}.fetch_spotify_profile",
            AsyncMock(return_value=("testuser", "acct-abc")),
        ) as mock_fetch:
            await refresh_sign_in("u1", storage)

        mock_fetch.assert_awaited_once_with("access")
        # The name is already cached, so only account_id is written.
        storage.update_extra_data.assert_awaited_once_with(
            "spotify", "u1", {"account_id": "acct-abc"}, account_name=None
        )
        storage.save_token.assert_not_awaited()

    async def test_no_fetch_when_name_and_account_id_already_cached(self) -> None:
        token = StoredToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=int(time.time()) + 3600,
            account_name="testuser",
            extra_data={"account_id": "acct-already-there"},
        )
        storage = make_storage(token)
        with patch(f"{_SVC}.fetch_spotify_profile", AsyncMock()) as mock_fetch:
            await refresh_sign_in("u1", storage)

        assert mock_fetch.await_args_list == []
        assert storage.update_extra_data.await_args_list == []

    async def test_marker_short_circuits_probe_with_cached_name(self) -> None:
        # A prior probe already asked /me and got no account_id back — the
        # unavailable marker must stop every later probe from re-fetching
        # (and re-upserting) on a token that will never yield one.
        token = StoredToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=int(time.time()) + 3600,
            account_name="testuser",
            extra_data={"account_id_unavailable": True},
        )
        storage = make_storage(token)
        with patch(f"{_SVC}.fetch_spotify_profile", AsyncMock()) as mock_fetch:
            await refresh_sign_in("u1", storage)

        assert mock_fetch.await_args_list == []
        assert storage.update_extra_data.await_args_list == []

    async def test_fetch_without_account_id_stamps_unavailable_marker(self) -> None:
        # /me answered but carried no account_id (older payload shape): stamp
        # the marker in the one save so the next probe short-circuits.
        token = StoredToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=int(time.time()) + 3600,
            account_name="testuser",
        )
        storage = make_storage(token)
        with patch(
            f"{_SVC}.fetch_spotify_profile",
            AsyncMock(return_value=("testuser", None)),
        ):
            await refresh_sign_in("u1", storage)

        storage.update_extra_data.assert_awaited_once_with(
            "spotify", "u1", {"account_id_unavailable": True}, account_name=None
        )
        storage.save_token.assert_not_awaited()

    async def test_failed_fetch_saves_nothing(self) -> None:
        # A network failure teaches nothing — no marker, no upsert; the next
        # probe simply tries again.
        token = StoredToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=int(time.time()) + 3600,
        )
        storage = make_storage(token)
        with patch(
            f"{_SVC}.fetch_spotify_profile",
            AsyncMock(return_value=(None, None)),
        ) as mock_fetch:
            await refresh_sign_in("u1", storage)

        assert mock_fetch.await_args_list == [call("access")]
        assert storage.update_extra_data.await_args_list == []

    async def test_backfill_sends_only_the_delta(self) -> None:
        # Sibling extra_data keys (authorized_at, ...) are preserved by the
        # storage-level jsonb merge — the probe must send ONLY the delta so
        # the narrow write can never clobber concurrent state.
        token = StoredToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=int(time.time()) + 3600,
            account_name="testuser",
            extra_data={"authorized_at": 1_700_000_000},
        )
        storage = make_storage(token)
        with patch(
            f"{_SVC}.fetch_spotify_profile",
            AsyncMock(return_value=("testuser", "acct-xyz")),
        ):
            await refresh_sign_in("u1", storage)

        storage.update_extra_data.assert_awaited_once_with(
            "spotify", "u1", {"account_id": "acct-xyz"}, account_name=None
        )
