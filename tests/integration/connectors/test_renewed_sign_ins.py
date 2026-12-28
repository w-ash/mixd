"""A sign-in that changes while mixd renews it, for each service that renews them.

The token store is real, and the service's token endpoint is the double.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import gc
import time
from urllib.parse import parse_qs
from uuid import uuid4

import httpx2
import pytest
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from src.domain.exceptions import ConnectorAuthRequiredError
from src.infrastructure.connectors._shared.connections import load_connection
from src.infrastructure.connectors._shared.oauth import RefreshableTokenManager
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.spotify import auth as spotify_auth
from src.infrastructure.connectors.spotify.auth import SpotifyTokenManager
from src.infrastructure.connectors.tidal import auth as tidal_auth
from src.infrastructure.connectors.tidal.auth import TidalTokenManager
from src.infrastructure.persistence.repositories.token_storage import (
    DatabaseTokenStorage,
    HeldTokenStorage,
)

_MANAGERS = {"spotify": SpotifyTokenManager, "tidal": TidalTokenManager}
_HOUR = 3600


def _sign_in(name: str, *, ends_in: int = _HOUR) -> StoredToken:
    return StoredToken(
        access_token=f"at-{name}",
        refresh_token=f"rt-{name}",
        expires_at=int(time.time()) + ends_in,
        account_name=name,
    )


class TokenEndpoint:
    """Renews each sign-in, except the ones in ``refuses``.

    With ``ends_the_old_one`` a refresh token works once. A ``token_type`` of more
    than 20 characters doesn't fit the table.
    """

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.refuses: set[str] = set()
        self.ends_the_old_one = False
        self.token_type = "Bearer"
        self.meanwhile: Callable[[], Awaitable[None]] | None = None

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        (refresh_token,) = parse_qs(request.content.decode())["refresh_token"]
        self.sent.append(refresh_token)
        refused = refresh_token in self.refuses
        if self.ends_the_old_one:
            self.refuses.add(refresh_token)
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile:
            await meanwhile()
        if refused:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        return httpx2.Response(
            200,
            json={
                "access_token": f"{refresh_token}-renewed",
                "refresh_token": f"{refresh_token}-next",
                "expires_in": _HOUR,
                "token_type": self.token_type,
            },
        )


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> TokenEndpoint:
    double = TokenEndpoint()

    def client() -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            base_url="https://auth.test", transport=httpx2.MockTransport(double)
        )

    monkeypatch.setattr(spotify_auth, "make_spotify_auth_client", client)
    monkeypatch.setattr(tidal_auth, "make_tidal_auth_client", client)
    return double


class _SignInThatRunsOut:
    """A user of each service, whose access token has run out."""

    storage = DatabaseTokenStorage()

    @pytest.fixture
    async def user_id(self, app_database: None, service: str) -> AsyncIterator[str]:
        user = f"renew-{uuid4().hex[:12]}"
        yield user
        await self.storage.delete_token(service, user)

    @pytest.fixture
    async def manager(self, service: str, user_id: str) -> RefreshableTokenManager:
        """It has read the sign-in "old", which has run out."""
        await self.storage.save_token(service, user_id, _sign_in("old", ends_in=-10))
        manager = _MANAGERS[service](storage=self.storage, user_id=user_id)
        manager._token_info = await self.storage.load_token(service, user_id)
        return manager

    async def _refresh_token(self, service: str, user_id: str) -> str | None:
        stored = await self.storage.load_token(service, user_id)
        return stored.get("refresh_token") if stored else None


@pytest.mark.parametrize("service", _MANAGERS)
class TestSignInThatChanges(_SignInThatRunsOut):
    async def _at_once(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
        ask: str,
    ) -> list[str | BaseException]:
        """What two managers get, when the second asks during the first's refresh."""
        other = _MANAGERS[service](storage=self.storage, user_id=user_id)
        other._token_info = await self.storage.load_token(service, user_id)
        second: list[asyncio.Task[str]] = []

        async def the_second_starts() -> None:
            second.append(asyncio.create_task(getattr(other, ask)()))
            _ = await asyncio.wait(second, timeout=0.2)

        endpoint.meanwhile = the_second_starts
        first = await asyncio.gather(getattr(manager, ask)(), return_exceptions=True)
        return first + await asyncio.gather(*second, return_exceptions=True)

    async def test_a_disconnect_during_the_refresh_stays(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        endpoint.meanwhile = lambda: self.storage.delete_token(service, user_id)

        with pytest.raises(ConnectorAuthRequiredError) as raised:
            _ = await manager.get_valid_token()

        assert raised.value.reason == "not_connected"
        assert await self.storage.load_token(service, user_id) is None

    async def test_a_new_sign_in_during_the_refresh_stays_and_is_used(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        endpoint.meanwhile = lambda: self.storage.save_token(
            service, user_id, _sign_in("new")
        )

        assert await manager.get_valid_token() == "at-new"

        assert await self._refresh_token(service, user_id) == "rt-new"

    @pytest.mark.parametrize("ask", ["get_valid_token", "force_refresh"])
    async def test_a_refusal_of_the_old_one_goes_on_with_the_new_one(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
        ask: str,
    ):
        endpoint.refuses = {"rt-old"}
        endpoint.meanwhile = lambda: self.storage.save_token(
            service, user_id, _sign_in("new")
        )

        assert await getattr(manager, ask)() == "at-new"

        assert endpoint.sent == ["rt-old"]
        assert await self._refresh_token(service, user_id) == "rt-new"

    @pytest.mark.parametrize("ask", ["get_valid_token", "force_refresh"])
    async def test_two_refreshes_at_once_leave_one_good_sign_in(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
        ask: str,
    ):
        """Two tabs at the hour, at a service that would refuse the second one."""
        endpoint.ends_the_old_one = True

        assert await self._at_once(service, user_id, manager, endpoint, ask) == [
            "rt-old-renewed",
            "rt-old-renewed",
        ]

        assert await self._refresh_token(service, user_id) == "rt-old-next"
        assert (await load_connection(service, user_id)).state == "usable"

    async def test_two_refreshes_at_once_of_a_dead_one_ask_to_reconnect(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        endpoint.refuses = {"rt-old"}

        answers = await self._at_once(
            service, user_id, manager, endpoint, "get_valid_token"
        )

        reasons = [getattr(answer, "reason", answer) for answer in answers]
        assert reasons == ["reconnect", "reconnect"]
        assert endpoint.sent == ["rt-old"]

    async def test_a_new_one_that_has_run_out_is_renewed(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        """The user signed in again in the CLI, more than an hour ago."""
        await self.storage.save_token(service, user_id, _sign_in("new", ends_in=-10))
        endpoint.refuses = {"rt-old"}

        assert await manager.get_valid_token() == "rt-new-renewed"

        assert await self._refresh_token(service, user_id) == "rt-new-next"

    async def test_a_refusal_of_the_new_one_too_ends_it(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        await self.storage.save_token(service, user_id, _sign_in("new", ends_in=-10))
        endpoint.refuses = {"rt-old", "rt-new"}

        with pytest.raises(ConnectorAuthRequiredError) as raised:
            _ = await manager.get_valid_token()

        assert raised.value.reason == "reconnect"
        assert endpoint.sent.count("rt-new") == 1
        verdict = await load_connection(service, user_id)
        assert (verdict.state, verdict.account_name) == ("reconnect", "new")

    async def test_a_disconnect_before_the_refusal_is_no_reconnect(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        endpoint.refuses = {"rt-old"}
        endpoint.meanwhile = lambda: self.storage.delete_token(service, user_id)

        with pytest.raises(ConnectorAuthRequiredError) as raised:
            _ = await manager.get_valid_token()

        assert raised.value.reason == "not_connected"

    async def test_a_store_that_fails_names_no_token(
        self,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        """What the database refuses holds the tokens, and its error reaches the log."""
        endpoint.token_type = "x" * 21

        with capture_logs() as logs, pytest.raises(DBAPIError) as raised:
            _ = await manager.get_valid_token()

        assert "INSERT INTO oauth_tokens" in str(raised.value)
        ended = [entry for entry in logs if entry["event"] == "Sign-in not renewed"]
        assert [entry["error_type"] for entry in ended] == ["DataError"]
        for told in (str(raised.value), str(logs)):
            assert "rt-old-renewed" not in told
            assert "rt-old-next" not in told


@pytest.mark.parametrize("service", _MANAGERS)
class TestRequestThatEndsDuringTheRenewal(_SignInThatRunsOut):
    """The browser goes away, or a time limit ends the request that needs the token."""

    async def _a_request_ends(
        self, manager: RefreshableTokenManager, endpoint: TokenEndpoint
    ) -> asyncio.Event:
        """End a request during its renewal, which the service answers after the event."""
        asked, answer = asyncio.Event(), asyncio.Event()

        async def the_service_takes_its_time() -> None:
            asked.set()
            _ = await answer.wait()

        endpoint.meanwhile = the_service_takes_its_time
        request = asyncio.create_task(manager.get_valid_token())
        _ = await asked.wait()
        _ = request.cancel()
        with pytest.raises(asyncio.CancelledError):
            _ = await request
        return answer

    async def test_the_renewed_one_is_stored_and_the_next_request_takes_it(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        """The service has ended the old refresh token by then."""
        endpoint.ends_the_old_one = True
        held = HeldTokenStorage()
        _ = await held.load_token(service, user_id)
        answer = await self._a_request_ends(manager, endpoint)

        # It waits for the renewal that is out.
        next_request = asyncio.create_task(manager.get_valid_token())
        _ = await asyncio.wait([next_request], timeout=0.2)
        answer.set()

        assert await next_request == "rt-old-renewed"
        assert endpoint.sent == ["rt-old"]
        assert await self._refresh_token(service, user_id) == "rt-old-next"
        stored = await held.load_token(service, user_id)
        assert stored is not None
        assert stored.get("access_token") == "rt-old-renewed"

    async def test_a_refusal_that_nobody_waits_for_is_no_stray_error(
        self,
        service: str,
        user_id: str,
        manager: RefreshableTokenManager,
        endpoint: TokenEndpoint,
    ):
        stray: list[dict[str, object]] = []
        asyncio.get_running_loop().set_exception_handler(
            lambda _, context: stray.append(context)
        )
        endpoint.refuses = {"rt-old"}
        answer = await self._a_request_ends(manager, endpoint)
        name = f"renew_sign_in:{service}"
        renewals = [task for task in asyncio.all_tasks() if task.get_name() == name]

        answer.set()
        _ = await asyncio.wait(renewals, timeout=5)
        renewals.clear()
        _ = gc.collect()

        assert stray == []
        assert (await load_connection(service, user_id)).state == "reconnect"
