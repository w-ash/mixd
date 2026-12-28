"""A server that stops lets a sign-in's renewal end, because its token exists nowhere else."""

import asyncio
from collections.abc import AsyncIterator, Iterator
import time
from unittest.mock import patch

import pytest

from src.infrastructure.connectors._shared import oauth
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.persistence.repositories.token_storage import (
    DatabaseTokenStorage,
)
from src.interface.api import app as app_module
from src.interface.api.app import lifespan

_USER = "renew-at-shutdown"
_storage = DatabaseTokenStorage()


def _sign_in(name: str) -> StoredToken:
    return StoredToken(
        access_token=f"at-{name}",
        refresh_token=f"rt-{name}",
        expires_at=int(time.time()) + 3600,
    )


@pytest.fixture
async def service_answers(app_database: None) -> AsyncIterator[asyncio.Event]:
    """A renewal is out that nobody waits for. The service answers after the event."""
    await _storage.save_token("tidal", _USER, _sign_in("old"))
    asked, answers = asyncio.Event(), asyncio.Event()

    async def refresh(_token: str, _current: StoredToken) -> StoredToken:
        asked.set()
        _ = await answers.wait()
        return _sign_in("new")

    request = asyncio.create_task(
        oauth.renew_sign_in(
            _storage, "tidal", _USER, _sign_in("old"), refresh, request_timeout=5
        )
    )
    _ = await asked.wait()
    _ = request.cancel()
    yield answers
    answers.set()
    if oauth._renewals:
        _ = await asyncio.wait(oauth._renewals)
    await _storage.delete_token("tidal", _USER)


@pytest.fixture(autouse=True)
def quiet_start() -> Iterator[None]:
    """The start-up work leaves logging and the other tests' temporary files alone."""
    with (
        patch("src.config.setup_logging"),
        patch(
            "src.interface.api.services.import_queue.cleanup_orphaned_queue_dirs",
        ),
        patch("src.infrastructure.persistence.repositories.factories.get_unit_of_work"),
    ):
        yield


async def test_a_stop_waits_for_a_renewal(service_answers: asyncio.Event):
    async with lifespan(None):
        _ = asyncio.get_running_loop().call_later(0.2, service_answers.set)

    stored = await _storage.load_token("tidal", _USER)
    assert stored is not None
    assert stored.get("refresh_token") == "rt-new"


async def test_a_stop_does_not_wait_for_ever(
    service_answers: asyncio.Event, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(app_module, "SHUTDOWN_RENEWAL_TIMEOUT_SECONDS", 0.1)

    async with asyncio.timeout(5):
        async with lifespan(None):
            pass

    assert oauth._renewals
