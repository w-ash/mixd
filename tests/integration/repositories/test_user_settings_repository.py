"""Settings that change in two places at once."""

import asyncio

import pytest
import sqlalchemy as sa

from src.infrastructure.persistence.repositories.user_settings import (
    UserSettingsRepository,
)
from tests.fixtures.contention import racing_sessions, wait_until_blocked

_USER = "settings-contention"

pytestmark = pytest.mark.slow


@pytest.mark.usefixtures("empty_database")
@pytest.mark.parametrize("stored", [{}, {"like_means": {"apple": "star"}}])
async def test_two_changes_at_once_both_hold(
    postgres_url: str, stored: dict[str, dict[str, str]]
):
    """A lost setting would send likes that the user just turned off."""
    async with racing_sessions(postgres_url, user_id=_USER) as sessions:
        async with sessions() as session:
            await UserSettingsRepository(session).patch(stored, _USER)
            await session.commit()

        async with sessions() as first, sessions() as second, sessions() as observer:
            await UserSettingsRepository(first).patch(
                {"like_means": {"spotify": "star"}, "theme_mode": "light"}, _USER
            )
            pid = await second.scalar(sa.text("SELECT pg_backend_pid()"))
            async with asyncio.TaskGroup() as tg:
                tg.create_task(
                    UserSettingsRepository(second).patch(
                        {"like_means": {"lastfm": "yah"}}, _USER
                    )
                )
                await wait_until_blocked(observer, pid)
                await first.commit()
            await second.commit()

        async with sessions() as session:
            settings = await UserSettingsRepository(session).load(_USER)

    assert settings == {
        "theme_mode": "light",
        "like_means": stored.get("like_means", {})
        | {"spotify": "star", "lastfm": "yah"},
    }
