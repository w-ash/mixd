"""What an import of likes keeps when something goes wrong half-way.

``test_likes_sync_rules.py`` has the same for services that Hypothesis makes up, and
``tests/integration/use_cases/test_likes_both_ways.py`` what it reads and stores.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from attrs import evolve
import pytest

from src.application.connector_protocols import LikesReader
from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases.import_likes import (
    ImportLikesCommand,
    ImportLikesUseCase,
)
from src.domain.entities import OperationResult, SyncCheckpoint
from src.domain.entities.connector import Connection, LikeTraits
from src.domain.entities.likes import LikedSong, LikesPage
from tests.fixtures import (
    TEST_USER_ID,
    make_connector_track,
    make_mock_connector_provider,
    make_mock_uow,
    make_track,
)

LAST_COMPLETE = datetime(2026, 12, 1, tzinfo=UTC)
# After it, so that every import has to read these likes.
LIKED = datetime(2026, 12, 20, tzinfo=UTC)


class _LockNotAvailable(Exception):
    sqlstate = "55P03"


def _page(
    number: int,
    *,
    last: bool = False,
    songs: int = 5,
    liked_at: datetime = LIKED,
    total: int | None = None,
    unreadable: Sequence[datetime] = (),
) -> LikesPage:
    return LikesPage(
        [
            LikedSong(make_connector_track(f"sp-{number}-{i}"), liked_at)
            for i in range(songs)
        ],
        cursor=None if last else f"after {number}",
        total=total,
        unreadable=unreadable,
    )


def _ingest(*, refuses: str = "", error: type[Exception] = RuntimeError):
    """Resolves each payload to a song. A batch with ``refuses`` in it throws."""

    async def ingest(_self, service, tracks, _uow, *, user_id):
        identifiers = [track.connector_track_identifier for track in tracks]
        if refuses in identifiers:
            raise error(refuses)
        return [
            make_track(connector_track_identifiers={service: identifier})
            for identifier in identifiers
        ]

    return patch.object(TrackResolutionService, "ingest", ingest)


@pytest.fixture
def uow():
    """A library without any song, whose last complete import is known."""
    provider = make_mock_connector_provider(AsyncMock(spec=LikesReader))
    provider.describe.return_value = evolve(
        provider.describe.return_value,
        display_name="Spotify",
        likes=LikeTraits(worth="yah", newest_first=True),
    )
    uow = make_mock_uow(connector_provider=provider)
    uow.get_connection_provider().connection = AsyncMock(
        return_value=Connection(state="usable", account_name="thom")
    )
    uow.get_connector_repository().find_tracks_by_connectors.return_value = {}
    uow.get_like_repository().get_liked_status_batch.return_value = {}
    stored = [
        SyncCheckpoint(
            user_id=TEST_USER_ID,
            service="spotify",
            entity_type="likes",
            cursor=f"{LAST_COMPLETE.isoformat()}||thom",
        )
    ]

    async def save(checkpoint: SyncCheckpoint) -> SyncCheckpoint:
        stored.append(checkpoint)
        return checkpoint

    checkpoints = uow.get_checkpoint_repository()
    checkpoints.get_or_create_sync_checkpoint = AsyncMock(
        side_effect=lambda **_: stored[-1]
    )
    checkpoints.save_sync_checkpoint.side_effect = save
    return uow


async def _import(
    uow,
    *answers: object,
    resolution: TrackResolutionService | None = None,
    **options: object,
) -> OperationResult:
    reader = uow.get_service_connector_provider().get_connector("spotify")
    reader.get_likes.side_effect = answers
    with patch("src.application.use_cases.import_likes.complete_after_import"):
        return await ImportLikesUseCase(resolution or TrackResolutionService()).execute(
            ImportLikesCommand(user_id=TEST_USER_ID, connector="spotify", **options),
            uow,
        )


def _pages_asked(uow) -> int:
    """Since the last time this was asked."""
    get_likes = uow.get_service_connector_provider().get_connector("spotify").get_likes
    asked = get_likes.await_count
    get_likes.reset_mock()
    return asked


def _marks(uow) -> list[str]:
    """The time of the last complete import, as each save left it."""
    calls = uow.get_checkpoint_repository().save_sync_checkpoint.await_args_list
    return [call.args[0].cursor.partition("|")[0] for call in calls]


@pytest.mark.parametrize(
    "error", [RuntimeError("Spotify is down"), asyncio.CancelledError()]
)
async def test_the_pages_before_a_failure_are_kept(uow, error: BaseException):
    """The next import reads from the start again, so nothing is left out."""
    with _ingest(), pytest.raises(type(error)):
        await _import(uow, _page(1), _page(2), error)

    assert uow.commit_batch.await_count == 2
    assert _marks(uow) == [LAST_COMPLETE.isoformat()] * 2


async def test_only_an_import_that_reads_everything_moves_the_mark(uow):
    began = datetime.now(UTC)

    with _ingest():
        await _import(uow, _page(1), _page(2, last=True))

    first, last = _marks(uow)
    assert first == LAST_COMPLETE.isoformat()
    # A minute before it began, for a service whose clock is behind.
    assert 59 < (began - datetime.fromisoformat(last)).total_seconds() <= 60


async def test_one_bad_song_costs_only_itself(uow):
    with _ingest(refuses="sp-1-2"):
        result = await _import(uow, _page(1), _page(2, last=True))

    assert result.summary_metrics.get("imported") == 9
    assert result.summary_metrics.get("failed") == 1
    assert not result.is_failure


@pytest.mark.parametrize(
    "bad_page",
    [_page(2, last=True), _page(2, last=True, unreadable=[LIKED])],
    ids=["it can't be stored", "it can't be read"],
)
async def test_a_song_that_fails_gets_one_more_try(uow, bad_page: LikesPage):
    """The next import reads back to it. The one after that reads only what is new."""
    refuses = "" if bad_page.unreadable else "sp-2-4"
    asked: list[int] = []
    with _ingest(refuses=refuses):
        for _ in range(3):
            result = await _import(uow, _page(1), bad_page)
            asked.append(_pages_asked(uow))

    assert asked == [2, 2, 1]
    # The last import didn't come to it.
    assert result.summary_metrics.get("failed") == 0


async def test_a_list_that_shrinks_while_it_is_read(uow):
    """A song moved up to a page that was read already, so nobody has seen it."""
    with _ingest():
        await _import(uow, _page(1, total=11), _page(2, last=True, total=10))

    assert set(_marks(uow)) == {LAST_COMPLETE.isoformat()}


async def test_an_old_song_that_fails_again_does_not_hold_the_next_import(uow):
    """The import before this one tried it already."""
    old = _page(2, last=True, liked_at=LAST_COMPLETE - timedelta(days=9))

    with _ingest(refuses="sp-2-0"):
        await _import(uow, _page(1), old)
        _pages_asked(uow)
        await _import(uow, _page(1), old)

    assert _pages_asked(uow) == 1


async def test_a_song_that_fails_in_a_forced_import_gets_one_more_try(uow):
    """It is older than the last import, where the next one would stop."""
    pages = (
        _page(1),
        _page(2, liked_at=LAST_COMPLETE - timedelta(days=1)),
        _page(3, last=True, liked_at=LAST_COMPLETE - timedelta(days=9)),
    )

    with _ingest(refuses="sp-3-0"):
        await _import(uow, *pages, force=True)
    _pages_asked(uow)
    with _ingest():
        result = await _import(uow, *pages)

    assert _pages_asked(uow) == 3
    assert result.summary_metrics.get("failed") == 0


async def test_another_account_is_read_from_its_first_like(uow):
    """The user can sign in to the service with another account, in the same place."""
    pages = (
        _page(1),
        _page(2, liked_at=LAST_COMPLETE - timedelta(days=1)),
        _page(3, last=True, liked_at=LAST_COMPLETE - timedelta(days=9)),
    )
    uow.get_connection_provider().connection.return_value = Connection(
        state="usable", account_name="jonny"
    )

    with _ingest():
        await _import(uow, *pages)

    assert _pages_asked(uow) == 3


async def test_a_song_that_fails_takes_no_place_in_the_limit(uow):
    """The one that it kept out would never come in, once the mark is past it."""
    pages = _page(1), _page(2, last=True, songs=1)

    with _ingest(refuses="sp-1-0"):
        first = await _import(uow, *pages, max_imports=3)
        await _import(uow, *pages, max_imports=3)

    assert first.summary_metrics.get("imported") == 3
    # A song of the first page was left out both times.
    assert set(_marks(uow)) == {LAST_COMPLETE.isoformat()}


@pytest.mark.parametrize(
    ("page", "limit", "tried"),
    [
        (_page(1, songs=60), None, 120),
        (_page(1, songs=250), 10, 100),
        (_page(1, last=True, songs=120), None, 120),
    ],
    ids=["page after page", "a limit", "at the end of the list"],
)
async def test_an_import_that_can_store_nothing_ends_early(
    uow, page: LikesPage, limit: int | None, tried: int
):
    """The songs are not at fault, so the next import tries them all again."""
    broken = AsyncMock(spec=TrackResolutionService)
    broken.ingest_isolating.side_effect = lambda _service, songs, *_, **__: ([], songs)
    pages = [evolve(page, cursor=page.cursor and str(n)) for n in range(9)]

    result = await _import(uow, *pages, max_imports=limit, resolution=broken)

    calls = broken.ingest_isolating.await_args_list
    assert sum(len(call.args[1]) for call in calls) == tried
    assert result.failure_message == (
        f"Stopped early: {tried} songs in a row could not be stored"
    )
    assert set(_marks(uow)) == {LAST_COMPLETE.isoformat()}


async def test_a_service_that_repeats_a_page_does_not_hold_the_import(uow):
    with _ingest(), pytest.raises(RuntimeError, match="same page"):
        await _import(uow, _page(1), _page(1), _page(1))

    assert set(_marks(uow)) == {LAST_COMPLETE.isoformat()}


@pytest.mark.parametrize("fails", ["ingest", "like"])
async def test_contention_ends_the_import_before_its_page_is_marked_read(
    uow, fails: str
):
    """The page's rows are locked by another writer, so no song of it is at fault."""
    refuses = "sp-1-0" if fails == "ingest" else ""
    if fails == "like":
        uow.get_like_repository().save_track_likes_batch.side_effect = _LockNotAvailable

    with (
        _ingest(refuses=refuses, error=_LockNotAvailable),
        pytest.raises(_LockNotAvailable),
    ):
        await _import(uow, _page(1, last=True))

    assert _marks(uow) == []
    uow.commit_batch.assert_not_awaited()
