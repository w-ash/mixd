"""The sign-in service, stubbed at the network.

Its refusals are in ``web/src/test/sign-in-answers.json``. The web suite holds that
file against the real Better Auth package (``sign-in-service.contract.test.ts``).
It lives there because the web build type-checks its tests without this folder.
"""

from collections.abc import Callable
import json
from pathlib import Path
from typing import Final

from attrs import define, field
import httpx2

_REPOSITORY: Final = Path(__file__).parents[2]
REFUSALS: Final[dict[str, tuple[int, str]]] = {
    name: (status, code)
    for name, (status, code) in json.loads(
        (_REPOSITORY / "web/src/test/sign-in-answers.json").read_text()
    ).items()
}


def refuse(name: str) -> httpx2.Response:
    status, code = REFUSALS[name]
    return httpx2.Response(status, json={"code": code, "message": name})


@define
class FakeAccount:
    user_id: str
    password: str | None = None


@define
class FakeSignInService:
    """Accounts by address, and the codes that are out, by purpose and address."""

    accounts: dict[str, FakeAccount] = field(factory=dict)
    codes: dict[tuple[str, str], str] = field(factory=dict)
    sessions: set[str] = field(factory=set)
    calls: list[str] = field(factory=list)
    # Answers in place of the service, for a path.
    instead: dict[str, Callable[[], httpx2.Response]] = field(factory=dict)
    # Answers that come once, before the service goes on as usual.
    first: dict[str, Callable[[], httpx2.Response]] = field(factory=dict)

    @property
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self._answer)

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/neondb/auth")
        self.calls.append(path)
        if path in self.first:
            return self.first.pop(path)()
        if path in self.instead:
            return self.instead[path]()
        body = json.loads(request.content)
        match path:
            case "/email-otp/check-verification-otp":
                return self._check(body)
            case "/sign-in/email":
                return self._sign_in(body)
            case "/sign-out":
                if request.headers["origin"] != "https://mixd.test":
                    return httpx2.Response(403, json={"code": "INVALID_ORIGIN"})
                self.sessions.discard(
                    request.headers["cookie"].removeprefix("__Secure-session=")
                )
                return httpx2.Response(200, json={"success": True})
            case _:
                return httpx2.Response(404)

    def _check(self, body: dict[str, str]) -> httpx2.Response:
        code = self.codes.get((body["type"], body["email"]))
        if code is None:
            return refuse("code that nobody got")
        if code != body["otp"]:
            return refuse("wrong code")
        if body["email"] not in self.accounts:
            return refuse("right code, no account")
        return httpx2.Response(200, json={"success": True})

    def _sign_in(self, body: dict[str, str]) -> httpx2.Response:
        account = self.accounts.get(body["email"])
        if account is None or account.password != body["password"]:
            return refuse("wrong password")
        session = f"session-{len(self.sessions)}"
        self.sessions.add(session)
        return httpx2.Response(
            200,
            headers={"set-cookie": f"__Secure-session={session}; Path=/; Secure"},
            json={"token": session, "user": {"id": account.user_id}},
        )
