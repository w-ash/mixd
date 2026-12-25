"""A Last.fm sign-in that Last.fm refuses, and whose account mixd writes to."""

import asyncio
from collections.abc import AsyncIterator
from urllib.parse import parse_qs
from uuid import uuid4

import httpx2
import pytest

from src.config import settings
from src.config.constants import BusinessLimits
from src.config.settings import CredentialsConfig
from src.domain.exceptions import ConnectorAuthRequiredError
from src.infrastructure.connectors._shared.connections import load_connection
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.lastfm.client import LastFMAPIClient
from src.infrastructure.connectors.lastfm.operations import LastFMOperations
from src.infrastructure.persistence.repositories.token_storage import (
    DatabaseTokenStorage,
)
from tests.fixtures import make_track
from tests.fixtures.connector_transport import FakeTokenStorage, recording

_REVOKED = {"error": 9, "message": "Invalid session key - Please re-authenticate"}


@pytest.fixture(autouse=True)
def _server_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """The person who runs this server has an account in its settings."""
    credentials = CredentialsConfig(
        lastfm_key="key",
        lastfm_secret="secret",
        lastfm_username="owner",
        lastfm_password="password",
    )
    monkeypatch.setattr(settings, "credentials", credentials)


@pytest.fixture
async def user_id(app_database: None) -> AsyncIterator[str]:
    """A user of the real store, whose row is deleted afterwards."""
    user = f"lfm-user-{uuid4().hex[:12]}"
    yield user
    await DatabaseTokenStorage().delete_token("lastfm", user)


def _client(
    answer: dict[str, object],
    *,
    user_id: str = "u1",
    storage: FakeTokenStorage | None = None,
    status: int = 200,
):
    handler, requests = recording(lambda _: httpx2.Response(status, json=answer))
    client = LastFMAPIClient(user_id=user_id)
    if storage is not None:
        client._storage = storage
    client._client._transport = httpx2.MockTransport(handler)
    return client, requests


@pytest.mark.parametrize("status", [200, 403])
async def test_a_revoked_session_ends_the_export_and_every_later_look_says_so(
    user_id: str, status: int
) -> None:
    """Last.fm's documents don't say which HTTP status an error 9 comes with."""
    await DatabaseTokenStorage().save_token(
        "lastfm", user_id, StoredToken(session_key="sk", account_name="ash")
    )
    client, _ = _client(_REVOKED, user_id=user_id, status=status)

    with pytest.raises(ConnectorAuthRequiredError) as raised:
        await LastFMOperations(client).love_tracks([make_track(title="Creep")])

    assert (raised.value.service, raised.value.reason) == ("lastfm", "reconnect")
    verdict = await load_connection("lastfm", user_id)
    assert (verdict.state, verdict.account_name) == ("reconnect", "ash")


@pytest.mark.parametrize(
    ("stored", "reason"),
    [
        (
            StoredToken(account_name="ash", extra_data={"reauth_required": True}),
            "reconnect",
        ),
        (None, "not_connected"),
    ],
)
async def test_nobody_elses_likes_go_to_the_owners_account(
    stored: StoredToken | None, reason: str
) -> None:
    """The server's password would love the songs on somebody else's account."""
    client, requests = _client(
        {"session": {"key": "owners-key"}}, storage=FakeTokenStorage(token=stored)
    )

    with pytest.raises(ConnectorAuthRequiredError) as raised:
        await client.get_session_key()

    assert raised.value.reason == reason
    assert requests == []


@pytest.mark.parametrize(
    ("user_id", "stored", "asked_about"),
    [
        ("u1", StoredToken(session_key="sk", account_name="ash"), ["ash"]),
        ("u1", None, None),
        (BusinessLimits.DEFAULT_USER_ID, None, ["owner"]),
    ],
    ids=["the user's account", "no account", "the owner's own"],
)
async def test_a_play_count_is_the_users_own(
    user_id: str, stored: StoredToken | None, asked_about: list[str] | None
) -> None:
    """Last.fm counts the plays of the account that the request names."""
    client, requests = _client(
        {"track": {"name": "Creep", "artist": {"name": "Radiohead"}}},
        user_id=user_id,
        storage=FakeTokenStorage(token=stored),
    )

    await client.get_track_info_comprehensive("Radiohead", "Creep")
    await client.get_track_info_comprehensive_by_mbid("mbid-1")

    named = [parse_qs(r.url.query.decode()).get("username") for r in requests]
    assert named == [asked_about, asked_about]


class _SlowStorage(FakeTokenStorage):
    """Lets the other calls run while it reads, as a database does."""

    async def load_token(self, service: str, user_id: str) -> StoredToken | None:
        await asyncio.sleep(0)
        return await super().load_token(service, user_id)


async def test_calls_that_start_together_share_one_password_sign_in() -> None:
    client, requests = _client(
        {"session": {"key": "owners-key"}},
        user_id=BusinessLimits.DEFAULT_USER_ID,
        storage=_SlowStorage(),
    )

    keys = await asyncio.gather(*(client.get_session_key() for _ in range(5)))

    assert set(keys) == {"owners-key"}
    assert len(requests) == 1


async def test_a_password_sign_in_names_the_setting_that_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings,
        "credentials",
        CredentialsConfig(
            lastfm_key="key", lastfm_secret="secret", lastfm_username="owner"
        ),
    )
    client, _ = _client({}, storage=FakeTokenStorage())

    with pytest.raises(ValueError, match="LASTFM_PASSWORD"):
        await client.sign_in_with_password()
