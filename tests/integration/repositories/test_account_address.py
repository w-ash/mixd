"""The write to the sign-in service's own table, as the table owner."""

import asyncio
from uuid import uuid4

import psycopg
import pytest
from structlog.testing import capture_logs

from src.domain.exceptions import AddressChangeRefusedError, ServiceUnavailableError
from src.infrastructure.persistence.repositories.account_address import (
    current_address,
    replace_address,
)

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
