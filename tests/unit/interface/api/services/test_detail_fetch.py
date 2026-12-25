"""When a page starts a lookup, joins one, or leaves the services alone."""

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
import time
from uuid import UUID, uuid7

import pytest

from src.interface.api.services import background, detail_fetch
from src.interface.api.services.detail_fetch import (
    RETRY_AFTER_SECONDS,
    SETTLING_SECONDS,
    DetailFetch,
    fetch_album_details,
    fetch_artist_details,
)
from tests.fixtures import TEST_USER_ID, make_album, make_artist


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


async def _settle(*services: _Service) -> None:
    for service in services:
        service.release.set()
    # Logged by ``launch_background``, not raised.
    _ = await asyncio.gather(*background._background_tasks, return_exceptions=True)


async def test_a_second_page_fetches_only_what_the_first_one_does_not() -> None:
    fetch, service = DetailFetch(), _Service()
    one, both, other = uuid7(), uuid7(), uuid7()

    assert fetch.request([one, both], service)
    assert fetch.request([both, other], service)
    await asyncio.sleep(0)

    assert service.batches == [[one, both], [other]]
    await _settle(service)


async def test_nothing_due_starts_nothing() -> None:
    fetch, service = DetailFetch(), _Service()

    assert not fetch.request([], service)
    assert not background._background_tasks


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """Move the loop's clock for what ``DetailFetch`` reads."""
    ahead = 0.0

    def _forward(seconds: float) -> None:
        nonlocal ahead
        ahead += seconds

    monkeypatch.setattr(detail_fetch, "monotonic", lambda: time.monotonic() + ahead)
    return _forward


@pytest.mark.parametrize("error", [None, RuntimeError("database is gone")])
async def test_a_page_reads_once_more_and_then_stops_waiting(
    error: Exception | None, clock: Callable[[float], None]
) -> None:
    """The rows can be from before the lookup saved, so the first read is not last.

    And it does stop, also when the lookup failed or left something open.
    """
    fetch, service = DetailFetch(), _Service(error)
    due = [uuid7()]
    assert fetch.request(due, service)
    await _settle(service)

    assert fetch.request(due, service)
    clock(SETTLING_SECONDS)
    assert not fetch.request(due, service)

    assert service.batches == [due]


async def test_what_stays_due_is_tried_again_after_a_while(
    clock: Callable[[float], None],
) -> None:
    fetch, service = DetailFetch(), _Service()
    due = [uuid7()]
    _ = fetch.request(due, service)
    await _settle(service)

    clock(RETRY_AFTER_SECONDS)
    assert fetch.request(due, service)

    await _settle(service)
    assert service.batches == [due, due]


async def test_a_lookup_that_hangs_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detail_fetch, "FETCH_TIMEOUT_SECONDS", 0.01)
    fetch, service = DetailFetch(), _Service()
    _ = fetch.request([uuid7()], service)

    _ = await asyncio.gather(*background._background_tasks, return_exceptions=True)

    assert not fetch._running


async def test_only_what_is_due_is_looked_up_each_kind_by_its_own_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch, for_albums, for_artists = DetailFetch(), _Service(), _Service()
    monkeypatch.setattr(detail_fetch, "_fetch", fetch)
    monkeypatch.setattr(detail_fetch, "run_enrich_albums", for_albums)
    monkeypatch.setattr(detail_fetch, "run_enrich_artists", for_artists)
    now = datetime.now(UTC)
    recent, old = now - timedelta(days=1), now - timedelta(days=900)
    album, artist = make_album("New"), make_artist("New")
    # Its proof can be gone by now, so it is asked again also when it is known.
    joined = make_artist("Joined", enriched_at=old, mbid="mb-1", lead_id=uuid7())
    settled_albums = [
        make_album("Unknown", enriched_at=recent),
        make_album("Known", enriched_at=old, release_group_mbid="rg-1"),
    ]
    settled_artists = [
        make_artist("Unknown", enriched_at=recent),
        make_artist("Known", enriched_at=old, mbid="mb-1"),
        make_artist("Joined", enriched_at=recent, mbid="mb-1", lead_id=uuid7()),
    ]

    assert fetch_album_details([album, *settled_albums], user_id=TEST_USER_ID)
    assert fetch_artist_details(
        [artist, joined, *settled_artists], user_id=TEST_USER_ID
    )
    await asyncio.sleep(0)
    assert for_albums.batches == [[album.id]]
    assert for_artists.batches == [[artist.id, joined.id]]
    assert not fetch_album_details(settled_albums, user_id=TEST_USER_ID)
    assert not fetch_artist_details(settled_artists, user_id=TEST_USER_ID)

    await _settle(for_albums, for_artists)
