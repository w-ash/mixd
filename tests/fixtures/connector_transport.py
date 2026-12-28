"""Shared transport-boundary doubles for connector client integration tests.

The connector ``test_client`` suites (Apple Music, Discogs, Tidal) all build
a real API client over an ``httpx2.MockTransport`` — same fake token
storage, same request recorder, same tenacity sleep capture. This module is
the single home for those byte-identical pieces; per-connector conftests
keep only what genuinely differs (payload builders + client wiring).
"""

from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Collection,
    Mapping,
)
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2

from src.infrastructure.connectors._shared.token_storage import (
    REJECTED_MARKER,
    StoredToken,
)

LOCK_MODULE = "src.infrastructure.persistence.repositories.token_refresh_lock"

type Handler = Callable[[httpx2.Request], httpx2.Response | Awaitable[httpx2.Response]]


class FakeTokenStorage:
    """In-memory TokenStorage double recording loads and saves.

    Set ``fail_saves`` to make every write raise — for asserting that a
    storage failure surfaces instead of being swallowed.
    """

    def __init__(self, token: StoredToken | None = None) -> None:
        self.token = token
        self.loads: list[tuple[str, str]] = []
        self.saved: list[tuple[str, str, StoredToken]] = []
        self.extra_updates: list[tuple[str, str, dict[str, object]]] = []
        self.rejected: list[tuple[str, str, str]] = []
        self.fail_saves = False

    async def load_token(self, service: str, user_id: str) -> StoredToken | None:
        self.loads.append((service, user_id))
        return self.token

    async def load_tokens(
        self, services: Collection[str], user_id: str
    ) -> Mapping[str, StoredToken | None]:
        return {s: await self.load_token(s, user_id) for s in services}

    async def mark_rejected(self, service: str, user_id: str, secret: str) -> None:
        if self.fail_saves:
            raise RuntimeError("storage write failed")
        self.rejected.append((service, user_id, secret))
        if self.token is not None and secret in self.token.values():
            extra_data = {**self.token.get("extra_data", {}), REJECTED_MARKER: True}
            self.token = StoredToken(extra_data=extra_data)

    async def save_token(
        self, service: str, user_id: str, token_data: StoredToken
    ) -> None:
        if self.fail_saves:
            raise RuntimeError("storage write failed")
        self.token = token_data
        self.saved.append((service, user_id, token_data))

    async def update_extra_data(
        self,
        service: str,
        user_id: str,
        updates: Mapping[str, object],
        *,
        account_name: str | None = None,
    ) -> None:
        if self.fail_saves:
            raise RuntimeError("storage write failed")
        self.extra_updates.append((service, user_id, dict(updates)))
        if self.token is None:
            return
        merged = dict(self.token.get("extra_data") or {})
        merged.update(updates)
        self.token["extra_data"] = merged
        if account_name is not None:
            self.token["account_name"] = account_name

    async def delete_token(self, service: str, user_id: str) -> None:
        self.token = None


def refresh_guard(rotated: StoredToken | None = None) -> MagicMock:
    """What a refresh finds under its lock: ``rotated``, if another one was first."""
    guard = MagicMock()
    guard.rotated_token = rotated
    guard.save = AsyncMock(return_value=True)
    return guard


def patch_single_flight(guard: MagicMock) -> tuple[Any, MagicMock]:
    """Give ``guard`` to each refresh, without a database: (patcher, call spy)."""
    spy = MagicMock()

    @asynccontextmanager
    async def flight(*args: object, **kwargs: object) -> AsyncGenerator[MagicMock]:
        spy(*args, **kwargs)
        yield guard

    return patch(f"{LOCK_MODULE}.single_flight_token_refresh", flight), spy


def recording(handler):
    """Wrap a handler so every request is captured for assertions."""
    requests: list[httpx2.Request] = []

    def _handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return handler(request)

    return _handler, requests


def recording_client(
    handler: Callable[[httpx2.Request], httpx2.Response], base_url: str
) -> tuple[httpx2.AsyncClient, list[httpx2.Request]]:
    """An HTTP client that answers from ``handler``, and the requests it gets."""
    recorder, requests = recording(handler)
    transport = httpx2.MockTransport(recorder)
    return httpx2.AsyncClient(base_url=base_url, transport=transport), requests


def sleep_recorder(retry_sleeps: list[float]):
    """Async sleep replacement that records durations instead of waiting.

    Swap it in for a tenacity policy's ``sleep`` so ``RetryAfterWait`` stays
    real and tests can assert the exact honored waits without wall time.
    """
    import asyncio

    async def record_sleep(seconds: float) -> None:
        retry_sleeps.append(seconds)
        await asyncio.sleep(0)

    return record_sleep
