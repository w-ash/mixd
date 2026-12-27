"""The pass that encrypts sign-ins which were stored before the server had a key."""

from collections.abc import Iterator

from cryptography.fernet import Fernet
from pydantic import SecretStr
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scripts.encrypt_stored_tokens import WrongKeyError, encrypt_stored
from src.config import settings
from src.infrastructure.persistence.database.models import DBOAuthToken
from src.infrastructure.persistence.repositories.token_encryption import (
    _get_fernet,
    decrypt_field,
    encrypt_field,
)
from tests.fixtures.tenants import RUNS_AS_OWNER

pytestmark = pytest.mark.owner_role(RUNS_AS_OWNER)

_ONE, _OTHER = "TEST_user_one", "TEST_user_other"


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    _use_new_key(monkeypatch)
    yield
    _get_fernet.cache_clear()


def _use_new_key(monkeypatch: pytest.MonkeyPatch) -> None:
    key = SecretStr(Fernet.generate_key().decode())
    monkeypatch.setattr(settings.security, "token_encryption_key", key)
    _get_fernet.cache_clear()


async def _store(session: AsyncSession, user: str, service: str, **secrets: str | None):
    session.add(
        DBOAuthToken(user_id=user, service=service, token_type="oauth2", **secrets)
    )
    await session.flush()


async def _stored(session: AsyncSession) -> dict[str, DBOAuthToken]:
    session.expire_all()
    rows = await session.scalars(
        select(DBOAuthToken).where(DBOAuthToken.user_id.in_([_ONE, _OTHER]))
    )
    return {row.service: row for row in rows}


async def test_every_users_plain_secrets_are_encrypted_and_still_say_the_same(
    db_session: AsyncSession,
):
    done = encrypt_field("new")
    await _store(db_session, _ONE, "spotify", access_token="a", refresh_token="r")
    await _store(db_session, _ONE, "tidal", access_token=done)
    await _store(db_session, _OTHER, "lastfm", session_key="s")

    tally = await encrypt_stored(db_session, apply=True)

    assert tally.readable == {"spotify": 2, "lastfm": 1}
    assert tally.encrypted == {"tidal": 1}
    rows = await _stored(db_session)
    assert rows["spotify"].access_token != "a"
    assert decrypt_field(rows["spotify"].access_token) == "a"
    assert decrypt_field(rows["spotify"].refresh_token) == "r"
    assert rows["spotify"].session_key is None
    assert rows["lastfm"].session_key != "s"
    assert decrypt_field(rows["lastfm"].session_key) == "s"
    assert rows["tidal"].access_token == done
    assert not (await encrypt_stored(db_session, apply=False)).readable


async def test_a_count_changes_nothing(db_session: AsyncSession):
    await _store(db_session, _ONE, "lastfm", session_key="s")

    tally = await encrypt_stored(db_session, apply=False)

    assert tally.readable == {"lastfm": 1}
    assert (await _stored(db_session))["lastfm"].session_key == "s"


async def test_nothing_is_written_beside_a_value_of_another_key(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    """Two keys in one table would lose the sign-ins of one of them."""
    await _store(db_session, _ONE, "tidal", access_token=encrypt_field("old"))
    await _store(db_session, _ONE, "lastfm", session_key="s")
    _use_new_key(monkeypatch)

    assert (await encrypt_stored(db_session, apply=False)).locked == {"tidal": 1}
    with pytest.raises(WrongKeyError):
        _ = await encrypt_stored(db_session, apply=True)

    assert (await _stored(db_session))["lastfm"].session_key == "s"
