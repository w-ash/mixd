"""The write to the sign-in service's own table, as the table owner."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from attrs import asdict, evolve
import psycopg
import pytest
from sqlalchemy import func, select, update
from structlog.testing import capture_logs

from src.domain.exceptions import AddressChangeRefusedError, ServiceUnavailableError
from src.infrastructure.persistence.database.models import DBOAuthRefreshToken
from src.infrastructure.persistence.database.system_engine import get_system_session
from src.infrastructure.persistence.repositories import oauth_as
from src.infrastructure.persistence.repositories.account_address import (
    current_address,
    replace_address,
)
from tests.fixtures.contention import wait_until_blocked_by

OLD, FIRST, SECOND = "ada@old.test", "ada@first.test", "ada@second.test"


@pytest.fixture
def user_id(neon_auth: psycopg.Connection) -> str:
    user_id = str(uuid4())
    neon_auth.execute(
        'INSERT INTO neon_auth."user" (id, email) VALUES (%s, %s)', (user_id, OLD)
    )
    return user_id


async def test_of_two_changes_at_once_one_is_refused(user_id: str) -> None:
    async def change(new: str) -> str:
        try:
            await replace_address(user_id, current=OLD, new=new)
        except AddressChangeRefusedError as refusal:
            return refusal.code
        return new

    results = await asyncio.gather(change(FIRST), change(SECOND))

    assert "ADDRESS_CHANGED" in results
    assert await current_address(user_id) in set(results) - {"ADDRESS_CHANGED"}


async def test_the_apps_own_role_can_not_do_it(
    user_id: str, neon_auth: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case of a deployment without the owner's URL. The error names nobody."""
    monkeypatch.delenv("MIGRATION_DATABASE_URL")

    with capture_logs() as logs, pytest.raises(ServiceUnavailableError) as refusal:
        await replace_address(user_id, current=OLD, new=FIRST)

    row = neon_auth.execute('SELECT email FROM neon_auth."user"').fetchone()
    assert row == (OLD,)
    assert [log["sqlstate"] for log in logs if log["log_level"] == "error"] == ["42501"]
    assert FIRST not in f"{logs} {refusal.value!r}"


class TestMcpTokenRenewedMeanwhile:
    """A client that renews its token reads the address first, and writes it later."""

    @pytest.fixture
    async def token(self, user_id: str) -> oauth_as.StoredRefreshToken:
        token = oauth_as.StoredRefreshToken(
            token_hash="old",
            family_id=uuid4(),
            client_id="client",
            user_id=user_id,
            email=OLD,
            scopes="",
            expires_at=datetime.now(UTC) + timedelta(days=1),
            revoked_at=None,
        )
        await oauth_as.create_refresh_token(token)
        return token

    async def test_the_change_comes_first(
        self, user_id: str, token: oauth_as.StoredRefreshToken
    ) -> None:
        await replace_address(user_id, current=OLD, new=FIRST)
        assert await oauth_as.rotate_refresh_token(
            "old", evolve(token, token_hash="new")
        )

        renewed = await oauth_as.load_refresh_token("new")
        assert renewed is not None
        assert renewed.email == FIRST

    async def test_the_renewal_comes_first(
        self, user_id: str, token: oauth_as.StoredRefreshToken
    ) -> None:
        async with get_system_session() as renewal:
            await renewal.execute(
                update(DBOAuthRefreshToken).values(revoked_at=datetime.now(UTC))
            )
            renewal.add(DBOAuthRefreshToken(**asdict(evolve(token, token_hash="new"))))
            await renewal.flush()
            pid = await renewal.scalar(select(func.pg_backend_pid()))
            assert pid is not None
            change = asyncio.create_task(
                replace_address(user_id, current=OLD, new=FIRST)
            )
            await wait_until_blocked_by(pid, change, renewal)
        await change

        renewed = await oauth_as.load_refresh_token("new")
        assert renewed is not None
        assert renewed.email == FIRST
