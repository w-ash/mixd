"""What mixd's server asks its sign-in service: Neon Auth, which runs Better Auth.

The browser does all other business with the service itself. The server asks only
where it must not take the browser's word: is this code right, is this password.

Nothing here logs or raises a code, a password or an address. An answer that
isn't listed raises ``ServiceUnavailableError``, so it proves nothing.

``web/src/test/sign-in-service.contract.test.ts`` holds each answer against the
real Better Auth package.
"""

from collections.abc import Mapping
from contextlib import suppress
from http import HTTPStatus
from typing import Final, Literal, NoReturn, cast
from uuid import uuid4

from attrs import define
import httpx2
from pydantic import SecretStr

from src.config import get_logger
from src.domain.exceptions import (
    AddressChangeRefusedError,
    RateLimitExceededError,
    ServiceUnavailableError,
)

logger = get_logger(__name__).bind(service="sign_in_service")

_TIMEOUT_SECONDS: Final = 15


@define(frozen=True, slots=True)
class _Answer:
    status: int
    body: Mapping[str, object]

    @property
    def error(self) -> tuple[int, str | None]:
        """Status and code, because a code alone isn't enough to go by."""
        code = self.body.get("code")
        return self.status, code if isinstance(code, str) else None

    @property
    def is_yes(self) -> bool:
        return self.status == HTTPStatus.OK and self.body.get("success") is True


_WRONG_CODE: Final = (400, "INVALID_OTP")
_NO_ACCOUNT: Final = (400, "USER_NOT_FOUND")
# The refusals of a code that the web app has words for.
_CODE_REFUSALS: Final[Mapping[tuple[int, str | None], str]] = {
    _WRONG_CODE: "INVALID_OTP",
    (400, "OTP_EXPIRED"): "OTP_EXPIRED",
    (403, "TOO_MANY_ATTEMPTS"): "TOO_MANY_ATTEMPTS",
    (400, "INVALID_EMAIL"): "INVALID_EMAIL",
}
_WRONG_PASSWORD: Final = {
    (401, "INVALID_EMAIL_OR_PASSWORD"),
    (400, "PASSWORD_TOO_LONG"),
}


class SignInService:
    """The service, asked on behalf of the page that sent ``origin``.

    The service takes a call with a session only from an origin it trusts. The
    page's own is one, because the user signed in there.
    """

    def __init__(
        self,
        url: str,
        *,
        origin: str | None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._url: str = url.rstrip("/")
        self._headers: dict[str, str] = {"origin": origin} if origin else {}
        self._transport: httpx2.AsyncBaseTransport | None = transport

    async def address_has_account(self, address: str, code: SecretStr) -> bool:
        """Check the sign-in code that ``address`` got. A wrong one raises.

        The service has no answer for "right code, no account" but an error. That
        error proves the address only while the service looks at the code first, so
        it counts only if a code that nobody got is still refused.
        """
        async with self._client() as client:
            answer = await self._check(client, "sign-in", address, code)
            if answer.is_yes:
                return True
            if answer.error != _NO_ACCOUNT:
                _refuse_code(answer)
            nobody = f"{uuid4().hex}@mixd.invalid"
            answer = await self._check(client, "sign-in", nobody, SecretStr("000000"))
            if answer.error != _WRONG_CODE:
                _refuse_answer("check of a code that nobody got", answer)
            return False

    async def check_confirmation_code(self, address: str, code: SecretStr) -> None:
        """Check the confirmation code that an account's address got."""
        async with self._client() as client:
            answer = await self._check(client, "email-verification", address, code)
            if not answer.is_yes:
                _refuse_code(answer)

    async def check_password(
        self, address: str, password: SecretStr, user_id: str
    ) -> None:
        """Check a user's password. A wrong one raises.

        Only a sign-in checks a password without a session, so this signs in and
        out again.
        """
        async with self._client() as client:
            answer = await self._post(
                client,
                "/sign-in/email",
                {
                    "email": address,
                    "password": password.get_secret_value(),
                    "rememberMe": False,
                },
            )
            if answer.error in _WRONG_PASSWORD:
                raise AddressChangeRefusedError("INVALID_PASSWORD")
            # Without its cookie, the service answers yes to a sign-out and ends
            # nothing.
            if answer.status != HTTPStatus.OK or not client.cookies:
                _refuse_answer("sign-in", answer)
            await self._sign_out(client)
            user = answer.body.get("user")
            if not isinstance(user, dict) or (
                cast("dict[str, object]", user).get("id") != user_id
            ):
                _refuse_answer("sign-in of this user", answer)

    async def _sign_out(self, client: httpx2.AsyncClient) -> None:
        """End the session of ``client``. It would last a day, so this tries twice."""
        for _ in range(2):
            with suppress(ServiceUnavailableError, RateLimitExceededError):
                if (await self._post(client, "/sign-out", {})).is_yes:
                    return
        logger.warning("sign_in_service_session_left")
        raise ServiceUnavailableError(_NO_ANSWER)

    def _client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            headers=self._headers, timeout=_TIMEOUT_SECONDS, transport=self._transport
        )

    async def _check(
        self,
        client: httpx2.AsyncClient,
        purpose: Literal["sign-in", "email-verification"],
        address: str,
        code: SecretStr,
    ) -> _Answer:
        return await self._post(
            client,
            "/email-otp/check-verification-otp",
            {"email": address, "type": purpose, "otp": code.get_secret_value()},
        )

    async def _post(
        self, client: httpx2.AsyncClient, path: str, body: dict[str, object]
    ) -> _Answer:
        try:
            response = await client.post(f"{self._url}{path}", json=body)
        except httpx2.HTTPError as error:
            logger.warning(
                "sign_in_service_failed", path=path, error=type(error).__name__
            )
            raise ServiceUnavailableError(_NO_ANSWER) from None
        if response.status_code == HTTPStatus.TOO_MANY_REQUESTS:
            raise RateLimitExceededError("Too many tries. Wait a minute.")
        try:
            content = cast("object", response.json())
        except ValueError:
            content = None
        return _Answer(
            response.status_code,
            cast("dict[str, object]", content) if isinstance(content, dict) else {},
        )


_NO_ANSWER: Final = "The sign-in service gave no usable answer. Nothing has changed."


def _refuse_code(answer: _Answer) -> NoReturn:
    if reason := _CODE_REFUSALS.get(answer.error):
        raise AddressChangeRefusedError(reason)
    _refuse_answer("check of a code", answer)


def _refuse_answer(step: str, answer: _Answer) -> NoReturn:
    status, code = answer.error
    logger.warning(
        "sign_in_service_unexpected_answer", step=step, status=status, code=code
    )
    raise ServiceUnavailableError(_NO_ANSWER)
