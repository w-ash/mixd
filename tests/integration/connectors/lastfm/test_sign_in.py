"""A Last.fm sign-in that Last.fm refuses, and whose account mixd writes to."""

import httpx2
import pytest

from src.config import settings
from src.config.settings import CredentialsConfig
from src.domain.exceptions import ConnectorAuthRequiredError
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.lastfm.client import LastFMAPIClient
from src.infrastructure.connectors.lastfm.operations import LastFMOperations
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


def _client(storage: FakeTokenStorage, answer: dict[str, object]):
    handler, requests = recording(lambda _: httpx2.Response(200, json=answer))
    client = LastFMAPIClient(user_id="u1")
    client._storage = storage
    client._client._transport = httpx2.MockTransport(handler)
    return client, requests


async def test_a_revoked_session_ends_the_export_and_is_marked() -> None:
    storage = FakeTokenStorage(token=StoredToken(session_key="sk"))
    client, _ = _client(storage, _REVOKED)

    with pytest.raises(ConnectorAuthRequiredError) as raised:
        await LastFMOperations(client).love_tracks([("Radiohead", "Creep")])

    assert (raised.value.service, raised.value.reason) == ("lastfm", "reconnect")
    assert storage.rejected == [("lastfm", "u1", "sk")]


async def test_a_users_dead_sign_in_never_becomes_the_owners() -> None:
    """The server's password would love the songs on somebody else's account."""
    storage = FakeTokenStorage(
        token=StoredToken(account_name="ash", extra_data={"reauth_required": True})
    )
    client, requests = _client(storage, {"session": {"key": "owners-key"}})

    with pytest.raises(ConnectorAuthRequiredError):
        await client.get_session_key()

    assert requests == []
