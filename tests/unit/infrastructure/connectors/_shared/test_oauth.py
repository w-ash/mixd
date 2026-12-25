"""Shared OAuth helpers: expiry buffer, dead-grant delete, refresh carry-forward.

The provider-agnostic pieces the Spotify and Tidal token managers both run
through: the buffered expiry check, the ``invalid_grant`` compare-and-delete
(which must never destroy a newer grant), and the refresh carry-forward merge
(providers omit fields they consider unchanged; extra_data/account_name are
mixd's own and never in a provider response).
"""

import time
from unittest.mock import AsyncMock, call

import httpx2
import pytest

from src.domain.exceptions import ConnectorAuthRequiredError, ConnectorInstanceError
from src.infrastructure.connectors._shared.oauth import (
    carry_forward_token_fields,
    raise_for_refused_refresh,
    token_expired,
)
from src.infrastructure.connectors._shared.token_storage import StoredToken

_UID = "user-1"
_SERVICE = "spotify"


class TestTokenExpired:
    def test_token_with_ample_validity_is_not_expired(self) -> None:
        token = StoredToken(expires_at=int(time.time()) + 3600)
        assert not token_expired(token)

    def test_token_past_expiry_is_expired(self) -> None:
        token = StoredToken(expires_at=int(time.time()) - 60)
        assert token_expired(token)

    def test_token_inside_the_300s_buffer_reads_as_expired(self) -> None:
        # 100s of validity left is inside the default 300s pre-expiry buffer.
        token = StoredToken(expires_at=int(time.time()) + 100)
        assert token_expired(token)

    def test_custom_buffer_is_honored(self) -> None:
        token = StoredToken(expires_at=int(time.time()) + 100)
        assert not token_expired(token, buffer_seconds=0)

    def test_token_without_expires_at_reads_as_expired(self) -> None:
        assert token_expired(StoredToken(access_token="at"))


class TestRaiseForRefusedRefresh:
    async def _refuse(self, status: int, body: dict[str, str]) -> AsyncMock:
        storage = AsyncMock()
        response = httpx2.Response(
            status, json=body, request=httpx2.Request("POST", "https://auth.example")
        )
        try:
            await raise_for_refused_refresh(
                response, storage, _SERVICE, _UID, "rt-refused"
            )
        finally:
            self.marked = storage.mark_rejected.await_args_list
        return storage

    async def test_a_dead_sign_in_is_marked_and_asked_for_again(self) -> None:
        with pytest.raises(ConnectorAuthRequiredError) as raised:
            await self._refuse(400, {"error": "invalid_grant"})

        assert (raised.value.service, raised.value.reason) == ("spotify", "reconnect")
        assert self.marked == [call("spotify", "user-1", "rt-refused")]

    @pytest.mark.parametrize("status", [400, 401])
    async def test_a_refusal_of_our_own_app_leaves_the_sign_in(
        self, status: int
    ) -> None:
        with pytest.raises(ConnectorInstanceError):
            await self._refuse(status, {"error": "invalid_client"})

        assert self.marked == []

    @pytest.mark.parametrize("status", [400, 503])
    async def test_any_other_failure_leaves_the_sign_in(self, status: int) -> None:
        with pytest.raises(httpx2.HTTPStatusError):
            await self._refuse(status, {"error": "temporarily_unavailable"})

        assert self.marked == []


class TestCarryForwardTokenFields:
    def _previous(self) -> StoredToken:
        return StoredToken(
            access_token="at-old",
            refresh_token="rt-old",
            scope="collection.read",
            extra_data={"authorized_at": 1_700_000_000},
            account_name="Wash",
        )

    def test_omitted_fields_are_carried_forward(self) -> None:
        merged = carry_forward_token_fields(
            StoredToken(access_token="at-new"), self._previous()
        )

        assert merged["access_token"] == "at-new"
        assert merged["refresh_token"] == "rt-old"
        assert merged["scope"] == "collection.read"
        assert merged["extra_data"] == {"authorized_at": 1_700_000_000}
        assert merged["account_name"] == "Wash"

    def test_returned_refresh_token_and_scope_win(self) -> None:
        # A genuinely rotated pair / changed grant must not be masked.
        merged = carry_forward_token_fields(
            StoredToken(
                access_token="at-new", refresh_token="rt-new", scope="new.scope"
            ),
            self._previous(),
        )

        assert merged["refresh_token"] == "rt-new"
        assert merged["scope"] == "new.scope"

    def test_no_previous_token_leaves_new_unchanged(self) -> None:
        new = StoredToken(access_token="at-new")

        merged = carry_forward_token_fields(new, None)

        assert merged == StoredToken(access_token="at-new")

    def test_null_refresh_token_counts_as_omitted(self) -> None:
        # Spotify's caller passes the raw parsed body, so a literal
        # ``"refresh_token": null`` must not satisfy the presence check.
        new = StoredToken(access_token="at-new")
        new["refresh_token"] = None  # type: ignore[typeddict-item]
        new["scope"] = ""

        merged = carry_forward_token_fields(new, self._previous())

        assert merged["refresh_token"] == "rt-old"
        assert merged["scope"] == "collection.read"

    def test_presented_grant_backstops_a_missing_previous(self) -> None:
        # No cached token to read from: the refresh token the caller just
        # POSTed is the grant, and it must survive into the stored pair.
        merged = carry_forward_token_fields(
            StoredToken(access_token="at-new"), None, refresh_token="rt-presented"
        )

        assert merged["refresh_token"] == "rt-presented"

    def test_presented_grant_loses_to_previous_and_to_new(self) -> None:
        from_previous = carry_forward_token_fields(
            StoredToken(access_token="at-new"),
            self._previous(),
            refresh_token="rt-presented",
        )
        from_new = carry_forward_token_fields(
            StoredToken(access_token="at-new", refresh_token="rt-new"),
            None,
            refresh_token="rt-presented",
        )

        assert from_previous["refresh_token"] == "rt-old"
        assert from_new["refresh_token"] == "rt-new"

    def test_previous_without_the_fields_adds_nothing(self) -> None:
        merged = carry_forward_token_fields(
            StoredToken(access_token="at-new"), StoredToken(access_token="at-old")
        )

        assert "refresh_token" not in merged
        assert "scope" not in merged
        assert "extra_data" not in merged
        assert "account_name" not in merged
