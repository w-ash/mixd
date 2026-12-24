"""When a page starts a lookup, joins one, or leaves the services alone."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

import pytest

from src.application.services import detail_fetch
from src.application.services.detail_fetch import (
    RETRY_AFTER_SECONDS,
    DetailFetch,
    fetch_album_details,
)
from tests.fixtures import TEST_USER_ID, make_album


class _Service:
    """Notes each batch it is asked for, and answers on ``release``."""

    def __init__(self, error: Exception | None = None) -> None:
        self.batches: list[list[UUID]] = []
        self.release = asyncio.Event()
        self.error = error

    async def __call__(self, entity_ids: Sequence[UUID], **_: object) -> None:
        self.batches.append(list(entity_ids))
        _ = await self.release.wait()
        if self.error:
            raise self.error


async def _settle(fetch: DetailFetch, service: _Service) -> None:
    service.release.set()
    await asyncio.gather(*fetch._tasks)


async def test_a_second_page_fetches_only_what_the_first_one_does_not() -> None:
    fetch, service = DetailFetch(), _Service()
    one, both, other = uuid7(), uuid7(), uuid7()

    assert fetch.request([one, both], service)
    assert fetch.request([both, other], service)
    await asyncio.sleep(0)

    assert service.batches == [[one, both], [other]]
    await _settle(fetch, service)


async def test_nothing_due_starts_nothing() -> None:
    fetch, service = DetailFetch(), _Service()

    assert not fetch.request([], service)
    assert not fetch._tasks


@pytest.mark.parametrize("error", [None, RuntimeError("database is gone")])
async def test_a_page_stops_waiting_when_the_lookup_ends(
    error: Exception | None,
) -> None:
    """Also when it failed, or left something open: the page would wait for ever."""
    fetch, service = DetailFetch(), _Service(error)
    due = [uuid7()]
    assert fetch.request(due, service)

    await _settle(fetch, service)

    assert not fetch.request(due, service)
    assert service.batches == [due]


async def test_what_stays_due_is_tried_again_after_a_while(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch, service = DetailFetch(), _Service()
    due = [uuid7()]
    _ = fetch.request(due, service)
    await _settle(fetch, service)
    loop = asyncio.get_running_loop()
    later = loop.time() + RETRY_AFTER_SECONDS

    with monkeypatch.context() as patched:
        patched.setattr(loop, "time", lambda: later)
        assert fetch.request(due, service)

    await _settle(fetch, service)
    assert service.batches == [due, due]


async def test_a_lookup_that_hangs_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detail_fetch, "FETCH_TIMEOUT_SECONDS", 0.01)
    fetch, service = DetailFetch(), _Service()
    due = [uuid7()]
    _ = fetch.request(due, service)

    await asyncio.gather(*fetch._tasks)

    assert not fetch.request(due, service)


async def test_only_the_albums_that_are_due_are_looked_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch, service = DetailFetch(), _Service()
    monkeypatch.setattr(detail_fetch, "_fetch", fetch)
    monkeypatch.setattr(detail_fetch, "run_enrich_albums", service)
    now = datetime.now(UTC)
    new = make_album("New")
    unknown = make_album("Unknown", enriched_at=now - timedelta(days=1))
    known = make_album(
        "Known", enriched_at=now - timedelta(days=900), release_group_mbid="rg-1"
    )

    assert fetch_album_details([new, unknown, known], user_id=TEST_USER_ID)
    await asyncio.sleep(0)
    assert service.batches == [[new.id]]
    assert not fetch_album_details([unknown, known], user_id=TEST_USER_ID)

    await _settle(fetch, service)
