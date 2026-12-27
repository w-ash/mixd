"""The change of an account's address, from the request to the rows.

The sign-in service is stubbed at the network. The database has production's two
roles, and only the owner may touch the service's table.
"""

from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from io import StringIO
import logging
from pathlib import Path
from uuid import uuid4

from fastapi import Request
import httpx2
import psycopg
import pytest
from structlog.testing import capture_logs

from src.config import settings
from src.config.logging import setup_logging
from src.infrastructure.persistence.repositories import oauth_as
from src.infrastructure.services.sign_in_service import SignInService
from src.interface.api.app import create_app
import src.interface.api.auth_gate as auth_gate_mod
from src.interface.api.routes.account import sign_in_service
from tests.fixtures.auth_keys import TEST_JWK_SET, sign_test_jwt
from tests.fixtures.sign_in_service import FakeAccount, FakeSignInService, refuse

OLD, NEW, OTHER = "ada@old.test", "ada@new.test", "grace@other.test"
PASSWORD, CODE, CURRENT_CODE = "a-password-1", "123456", "654321"
CHECK_PATH = "/email-otp/check-verification-otp"
SERVICE_URL = "https://auth.mixd.test/neondb/auth"


class Account:
    """Ada, signed in, with one MCP client. Grace has the same, and stays as she is."""

    def __init__(self, owner: psycopg.Connection, service: FakeSignInService) -> None:
        self.owner = owner
        self.service = service
        # A user of their own, because the route counts the tries of each.
        self.user_id, self.other_id = str(uuid4()), str(uuid4())
        for user_id, address in ((self.user_id, OLD), (self.other_id, OTHER)):
            self.add(user_id, address)
            service.accounts[address] = FakeAccount(user_id, PASSWORD)
        service.codes = {
            ("sign-in", NEW): CODE,
            ("email-verification", OLD): CURRENT_CODE,
        }

    def add(self, user_id: str, address: str) -> None:
        self.owner.execute(
            'INSERT INTO neon_auth."user" (id, email) VALUES (%s, %s)',
            (user_id, address),
        )
        self.owner.execute(
            """
            INSERT INTO oauth_refresh_tokens
                (id, token_hash, family_id, client_id, user_id, email, scopes,
                 expires_at, created_at, updated_at)
            VALUES (gen_random_uuid(), %s, gen_random_uuid(), 'c', %s, %s, '',
                    now(), now(), now())
            """,
            (f"token-{user_id}", user_id, address),
        )
        self.owner.execute(
            """
            INSERT INTO oauth_authorization_codes
                (id, code_hash, client_id, user_id, email, scopes, code_challenge,
                 redirect_uri, redirect_uri_provided_explicitly, expires_at,
                 created_at, updated_at)
            VALUES (gen_random_uuid(), %s, 'c', %s, %s, '', 'x', 'x', true, now(),
                    now(), now())
            """,
            (f"code-{user_id}", user_id, address),
        )

    def rows(self, user_id: str) -> list[tuple[object, ...]]:
        """The address in each place that holds it, and whether it is confirmed."""
        return self.owner.execute(
            """
            SELECT email, "emailVerified" FROM neon_auth."user" WHERE id = %(u)s
            UNION ALL
            SELECT email, NULL FROM oauth_refresh_tokens WHERE user_id = %(u)s::text
            UNION ALL
            SELECT email, NULL FROM oauth_authorization_codes
            WHERE user_id = %(u)s::text
            """,
            {"u": user_id},
        ).fetchall()

    def verifications(self) -> list[object]:
        found = self.owner.execute(
            "SELECT value FROM neon_auth.verification "
            "ORDER BY value <> '123456:0', value"
        )
        return [value for (value,) in found]

    def assert_nothing_changed(self) -> None:
        assert self.rows(self.user_id) == [(OLD, False), (OLD, None), (OLD, None)]
        assert self.rows(self.other_id) == [
            (OTHER, False),
            (OTHER, None),
            (OTHER, None),
        ]
        assert self.service.sessions == set()


@pytest.fixture
def account(neon_auth: psycopg.Connection) -> Account:
    return Account(neon_auth, FakeSignInService())


@pytest.fixture
async def ada(
    account: Account, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[httpx2.AsyncClient]:
    """Ada's browser, on a mixd that lets in three addresses."""
    monkeypatch.setattr(settings.server, "neon_auth_url", SERVICE_URL)
    monkeypatch.setattr(
        settings.server, "neon_auth_jwks_url", "https://test.neonauth.example/jwks"
    )
    monkeypatch.setattr(
        settings.server, "allowed_emails", f"{OLD}, {OTHER}, Ada@New.test"
    )

    async def keys(_url: str):
        return TEST_JWK_SET

    monkeypatch.setattr(auth_gate_mod, "get_jwk_set", keys)
    app = create_app()

    def service(request: Request) -> SignInService:
        return SignInService(
            SERVICE_URL,
            origin=request.headers["origin"],
            transport=account.service.transport,
        )

    app.dependency_overrides[sign_in_service] = service
    token = sign_test_jwt(sub=account.user_id, email=OLD)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="https://mixd.test",
        headers={"authorization": f"Bearer {token}", "origin": "https://mixd.test"},
    ) as client:
        yield client


async def check(ada: httpx2.AsyncClient, address: str) -> tuple[int, str | None]:
    return answer(
        await ada.post("/api/v1/account/address/check", json={"new_address": address})
    )


async def change(ada: httpx2.AsyncClient, **fields: str) -> tuple[int, str | None]:
    """Status and error code of a change that is right, but for ``fields``."""
    body = {"new_address": NEW, "code": CODE, "password": PASSWORD} | fields
    response = await ada.post("/api/v1/account/address", json=body)
    return answer(response)


def answer(response: httpx2.Response) -> tuple[int, str | None]:
    if response.status_code == 204:
        return 204, None
    return response.status_code, response.json()["error"]["code"]


class TestChange:
    @pytest.mark.parametrize(
        "proof",
        [{"password": PASSWORD}, {"password": "", "current_code": CURRENT_CODE}],
        ids=["password", "code to the old address"],
    )
    async def test_the_new_address_is_in_every_place(
        self, ada: httpx2.AsyncClient, account: Account, proof: dict[str, str]
    ) -> None:
        # A phone's keyboard can write a capital and add a space.
        assert await change(ada, new_address=" Ada@New.test ", **proof) == (204, None)

        assert account.rows(account.user_id) == [(NEW, True), (NEW, None), (NEW, None)]
        assert account.rows(account.other_id) == [
            (OTHER, False),
            (OTHER, None),
            (OTHER, None),
        ]
        assert account.service.sessions == set()
        changed_at = account.owner.execute(
            'SELECT "updatedAt" FROM neon_auth."user" WHERE id = %s', (account.user_id,)
        ).fetchone()
        assert changed_at is not None
        assert changed_at[0] > datetime(2026, 1, 2, tzinfo=UTC)

    async def test_a_password_link_in_the_old_mailbox_stops_working(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        """The service stores it with the user's id, so it outlives the address."""
        for kind, value in (
            ("reset-password", account.user_id),
            ("delete-account", account.user_id),
            ("reset-password", account.other_id),
            ("sign-in-otp", "123456:0"),
        ):
            account.owner.execute(
                "INSERT INTO neon_auth.verification VALUES (%s, %s)",
                (f"{kind}:{value}", value),
            )

        assert await change(ada, password="guess") == (422, "INVALID_PASSWORD")
        assert len(account.verifications()) == 4
        assert await change(ada) == (204, None)

        assert account.verifications() == ["123456:0", account.other_id]

    async def test_goes_by_the_address_of_now_and_not_by_the_token(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        """A token keeps the old address for minutes after a change."""
        assert await change(ada) == (204, None)
        account.service.accounts[NEW] = account.service.accounts.pop(OLD)
        account.service.codes["sign-in", OLD] = CODE

        for address, says in ((NEW, (422, "ADDRESS_UNCHANGED")), (OLD, (204, None))):
            assert await check(ada, address) == says
        assert await change(ada, new_address=OLD) == (204, None)
        assert account.rows(account.user_id)[0] == (OLD, True)

    async def test_a_new_mcp_sign_in_gets_the_address_of_now(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        assert await change(ada) == (204, None)
        request_id = await oauth_as.create_authorization_request(
            "client",
            "A client",
            {
                "state": None,
                "scopes": None,
                "code_challenge": "x",
                "redirect_uri": "https://client.test/callback",
                "redirect_uri_provided_explicitly": True,
            },
        )

        response = await ada.post(f"/api/v1/oauth/consent/{request_id}/approve")

        assert response.status_code == 200
        addresses = account.owner.execute(
            "SELECT email FROM oauth_authorization_codes WHERE user_id = %s",
            (account.user_id,),
        ).fetchall()
        assert addresses == [(NEW,), (NEW,)]


class TestRefusals:
    @pytest.mark.parametrize(
        ("fields", "code"),
        [
            ({"code": "000000"}, "INVALID_OTP"),
            ({"password": "another"}, "INVALID_PASSWORD"),
            ({"password": ""}, "INVALID_PASSWORD"),
            ({"password": "", "current_code": "000000"}, "INVALID_CURRENT_OTP"),
            # The two codes aren't worth the same.
            ({"password": "", "current_code": CODE}, "INVALID_CURRENT_OTP"),
        ],
    )
    async def test_a_wrong_proof_changes_nothing(
        self,
        ada: httpx2.AsyncClient,
        account: Account,
        fields: dict[str, str],
        code: str,
    ) -> None:
        assert await change(ada, **fields) == (422, code)
        account.assert_nothing_changed()

    @pytest.mark.parametrize(
        ("name", "code"),
        [
            ("expired code", "OTP_EXPIRED"),
            ("code after too many tries", "TOO_MANY_ATTEMPTS"),
        ],
    )
    async def test_a_code_that_no_longer_works(
        self, ada: httpx2.AsyncClient, account: Account, name: str, code: str
    ) -> None:
        account.service.instead[CHECK_PATH] = lambda: refuse(name)

        assert await change(ada) == (422, code)
        account.assert_nothing_changed()

    @pytest.mark.parametrize(
        ("address", "code"),
        [
            ("ada", "INVALID_EMAIL"),
            ("ada@new.test, eve@new.test", "INVALID_EMAIL"),
            ("ADA@old.test", "ADDRESS_UNCHANGED"),
            ("ada@elsewhere.test", "ADDRESS_NOT_ALLOWED"),
        ],
    )
    async def test_an_address_that_can_not_be_had_is_refused_before_any_code(
        self, ada: httpx2.AsyncClient, account: Account, address: str, code: str
    ) -> None:
        assert await check(ada, address) == (422, code)
        # The change asks again, because the page may not have.
        assert await change(ada, new_address=address) == (422, code)
        assert account.service.calls == []
        account.assert_nothing_changed()

    async def test_only_the_right_code_tells_that_an_address_has_an_account(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        account.service.codes["sign-in", OTHER] = CODE
        for address in (OTHER, NEW):
            assert await check(ada, address) == (204, None)
            wrong = await change(ada, new_address=address, code="000000")
            assert wrong == (422, "INVALID_OTP")

        assert await change(ada, new_address=OTHER) == (422, "ADDRESS_TAKEN")
        account.assert_nothing_changed()

    async def test_an_address_that_was_taken_in_the_last_moment(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        account.add(str(uuid4()), NEW)

        assert await change(ada) == (422, "ADDRESS_TAKEN")
        account.assert_nothing_changed()

    async def test_the_sixth_try_in_a_minute_has_to_wait(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        for _ in range(5):
            assert await change(ada, password="guess") == (422, "INVALID_PASSWORD")

        assert await change(ada) == (429, "RATE_LIMIT_EXCEEDED")
        account.assert_nothing_changed()

    async def test_the_allowlist_can_not_be_read_out(
        self, ada: httpx2.AsyncClient
    ) -> None:
        for number in range(10):
            guess = await check(ada, f"guess-{number}@new.test")
            assert guess == (422, "ADDRESS_NOT_ALLOWED")

        assert await check(ada, OTHER) == (429, "RATE_LIMIT_EXCEEDED")
        # It has a limit of its own, so the user can still make a change.
        assert await change(ada) == (204, None)

    async def test_a_mixd_without_neon_auth_has_no_such_route(
        self, client: httpx2.AsyncClient
    ) -> None:
        for path, body in (
            ("/api/v1/account/address/check", {"new_address": NEW}),
            ("/api/v1/account/address", {"new_address": NEW, "code": CODE}),
        ):
            assert answer(await client.post(path, json=body)) == (404, "NOT_FOUND")


def _down() -> httpx2.Response:
    raise httpx2.ConnectError("down")


class TestUnexpectedAnswers:
    """Whatever the service says that mixd doesn't know, the address stays."""

    @pytest.mark.parametrize(
        ("path", "says"),
        [
            # A service that looks for the account before it looks at the code.
            (CHECK_PATH, lambda: refuse("right code, no account")),
            (CHECK_PATH, lambda: httpx2.Response(404, json={"code": "USER_NOT_FOUND"})),
            (CHECK_PATH, lambda: httpx2.Response(200, json={})),
            (CHECK_PATH, lambda: httpx2.Response(500, text="<html>")),
            (CHECK_PATH, lambda: httpx2.Response(400, json={"code": {"a": 1}})),
            (CHECK_PATH, _down),
            ("/sign-in/email", lambda: httpx2.Response(500, json=None)),
            ("/sign-in/email", _down),
            # It says nothing about the password.
            (
                "/sign-in/email",
                lambda: httpx2.Response(403, json={"code": "EMAIL_NOT_VERIFIED"}),
            ),
            # Without a cookie there would be no session to end.
            ("/sign-in/email", lambda: httpx2.Response(200, json={"user": {}})),
        ],
    )
    async def test_nothing_changes(
        self,
        ada: httpx2.AsyncClient,
        account: Account,
        path: str,
        says: Callable[[], httpx2.Response],
    ) -> None:
        account.service.instead[path] = says

        assert await change(ada) == (503, "SERVICE_UNAVAILABLE")
        account.assert_nothing_changed()

    async def test_a_password_that_opens_another_account(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        account.service.accounts[OLD].user_id = account.other_id

        assert await change(ada) == (503, "SERVICE_UNAVAILABLE")
        account.assert_nothing_changed()

    async def test_a_session_that_does_not_end(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        account.service.instead["/sign-out"] = lambda: httpx2.Response(403, json={})

        assert await change(ada) == (503, "SERVICE_UNAVAILABLE")
        assert account.rows(account.user_id)[0] == (OLD, False)

    @pytest.mark.parametrize(
        "says", [lambda: httpx2.Response(429), lambda: httpx2.Response(500), _down]
    )
    async def test_a_session_that_ends_at_the_second_try(
        self,
        ada: httpx2.AsyncClient,
        account: Account,
        says: Callable[[], httpx2.Response],
    ) -> None:
        account.service.first["/sign-out"] = says

        assert await change(ada) == (204, None)
        assert account.service.sessions == set()

    async def test_too_many_calls_at_the_service(
        self, ada: httpx2.AsyncClient, account: Account
    ) -> None:
        account.service.instead[CHECK_PATH] = lambda: httpx2.Response(429)

        assert await change(ada) == (429, "RATE_LIMIT_EXCEEDED")
        account.assert_nothing_changed()


async def test_the_log_names_the_user_and_no_secret(
    ada: httpx2.AsyncClient, account: Account, caplog: pytest.LogCaptureFixture
) -> None:
    with capture_logs() as logs, caplog.at_level("DEBUG"):
        assert await change(ada, code="000000") == (422, "INVALID_OTP")
        assert await change(ada, password="guess") == (422, "INVALID_PASSWORD")
        account.service.instead[CHECK_PATH] = lambda: httpx2.Response(418, json={})
        assert await change(ada) == (503, "SERVICE_UNAVAILABLE")
        account.service.instead.clear()
        assert await change(ada) == (204, None)

    changes = [log for log in logs if log["event"] == "account_address_changed"]
    assert [log["user_id"] for log in changes] == [account.user_id]
    said = f"{logs} {caplog.text}"
    for secret in (OLD, NEW, PASSWORD, "guess", CODE, "000000"):
        assert secret not in said


@pytest.mark.parametrize("sink", ["console", "file"])
async def test_a_crash_logs_no_secret(
    ada: httpx2.AsyncClient,
    account: Account,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sink: str,
) -> None:
    """A traceback with local variables would hold the body of the request."""

    def crash() -> httpx2.Response:
        raise RuntimeError("something new")

    account.service.instead[CHECK_PATH] = crash
    monkeypatch.setattr(settings.logging, "log_file", tmp_path / "mixd.log")
    # `setup_logging` changes the root logger, and this puts it back.
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(logging.getLogger(), "level", logging.WARNING)
    console = StringIO()
    setup_logging(console_stream=console)

    with pytest.raises(RuntimeError, match="something new"):
        await change(ada)

    said = (
        console.getvalue() if sink == "console" else (tmp_path / "mixd.log").read_text()
    )
    assert "something new" in said
    for secret in (OLD, NEW, PASSWORD, CODE):
        assert secret not in said
