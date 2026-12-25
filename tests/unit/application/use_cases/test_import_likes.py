"""What an import of likes keeps when something goes wrong half-way.

``test_likes_sync_rules.py`` has services that Hypothesis makes up, and
``tests/integration/use_cases/test_likes_both_ways.py`` what it reads and stores.
"""

import asyncio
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
OLDER = LAST_COMPLETE - timedelta(days=9)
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
    unreadable: int = 0,
    empty: int = 0,
) -> LikesPage:
    return LikesPage(
        [
            LikedSong(make_connector_track(f"sp-{number}-{i}"), liked_at)
            for i in range(songs)
        ],
        cursor=None if last else f"after {number}",
        total=total,
        unreadable=unreadable,
        empty=empty,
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
        return_value=Connection(state="usable", account_id="thom")
    )
    uow.get_connector_repository().find_tracks_by_connectors.return_value = {}
    uow.get_like_repository().get_liked_status_batch.return_value = {}
    stored = [
        SyncCheckpoint(
            user_id=TEST_USER_ID,
            service="spotify",
            entity_type="likes",
            cursor=f"{LAST_COMPLETE.isoformat()}|thom",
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
    **options: object,
) -> OperationResult:
    reader = uow.get_service_connector_provider().get_connector("spotify")
    reader.get_likes.side_effect = answers
    with patch("src.application.use_cases.import_likes.complete_after_import"):
        return await ImportLikesUseCase().execute(
            ImportLikesCommand(user_id=TEST_USER_ID, connector="spotify", **options),
            uow,
        )


def _mark(uow) -> str:
    """When the last complete import began, as the checkpoint has it now."""
    [saved] = uow.get_checkpoint_repository().save_sync_checkpoint.await_args.args
    return saved.cursor.partition("|")[0]


@pytest.mark.parametrize(
    "error", [RuntimeError("Spotify is down"), asyncio.CancelledError()]
)
async def test_the_pages_before_a_failure_are_kept(uow, error: BaseException):
    """The next import reads from the start again, so nothing is left out."""
    with _ingest(), pytest.raises(type(error)):
        await _import(uow, _page(1), _page(2), error)

    assert uow.commit_batch.await_count == 2
    uow.get_checkpoint_repository().save_sync_checkpoint.assert_not_awaited()


async def test_an_import_that_stored_everything_moves_the_mark(uow):
    began = datetime.now(UTC)

    with _ingest():
        # Some services say only once how many likes there are.
        await _import(uow, _page(1, total=10), _page(2, last=True))

    # A minute before it began, for a service whose clock is behind.
    behind = began - datetime.fromisoformat(_mark(uow))
    assert 59 < behind.total_seconds() <= 60


async def test_one_bad_song_costs_only_itself(uow):
    with _ingest(refuses="sp-1-2"):
        result = await _import(uow, _page(1), _page(2, last=True))

    assert result.summary_metrics.get("imported") == 9
    assert result.summary_metrics.get("failed") == 1
    assert not result.is_failure


async def test_an_import_that_could_store_nothing_has_failed(uow):
    """Else the schedule and Activity call it a success."""
    with _ingest(refuses="sp-1-0"):
        result = await _import(uow, _page(1, songs=1, last=True))

    assert result.failure_message == "None of 1 likes could be stored"


async def test_an_entry_without_a_song_doesnt_hold_the_mark(uow):
    """It never gets one, so each import would read the whole list again."""
    with _ingest():
        result = await _import(uow, _page(1, last=True, total=6, empty=1))

    assert result.summary_metrics.get("empty") == 1
    assert _mark(uow) != LAST_COMPLETE.isoformat()


async def test_a_mark_ahead_of_the_clock_is_none(uow):
    """No import has read up to there, and the likes behind it would stay hidden."""
    checkpoints = uow.get_checkpoint_repository()
    ahead = datetime.now(UTC) + timedelta(days=3)
    checkpoints.get_or_create_sync_checkpoint.side_effect = [
        SyncCheckpoint(
            TEST_USER_ID, "spotify", "likes", cursor=f"{ahead.isoformat()}|thom"
        )
    ]

    with _ingest():
        result = await _import(uow, _page(1), _page(2, last=True))

    assert result.summary_metrics.get("imported") == 10


@pytest.mark.parametrize(
    ("pages", "options"),
    [
        ([_page(1), _page(2, last=True, unreadable=1)], {}),
        ([_page(1), _page(2, last=True)], {"max_imports": 5}),
        ([_page(1, total=11), _page(2, last=True, total=11)], {}),
        (
            [
                _page(1, total=16),
                _page(2, total=15),
                _page(3, liked_at=OLDER, total=15),
            ],
            {},
        ),
        ([_page(1, songs=0, last=True)], {}),
    ],
    ids=[
        "a song can't be read",
        "a limit",
        "the list is cut short",
        "the list got shorter, so a song moved to a page that was read already",
        "no answer",
    ],
)
async def test_an_import_that_left_something_out_leaves_the_mark(uow, pages, options):
    """The next one then reads all of it again."""
    with _ingest():
        await _import(uow, *pages, **options)

    assert _mark(uow) == LAST_COMPLETE.isoformat()


@pytest.mark.parametrize(
    ("account_id", "pages_read"),
    [("thom", 2), ("jonny", 3), (None, 3)],
    ids=["the same account", "another account", "an account that is not known"],
)
async def test_the_mark_belongs_to_one_account(uow, account_id: str | None, pages_read):
    """The user can sign in to the service with another account, in the same place."""
    uow.get_connection_provider().connection.return_value = Connection(
        state="usable", account_id=account_id
    )

    with _ingest():
        result = await _import(
            uow,
            _page(1),
            _page(2, liked_at=OLDER),
            _page(3, last=True, liked_at=OLDER),
        )

    assert result.summary_metrics.get("imported") == 5 * pages_read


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

    uow.get_checkpoint_repository().save_sync_checkpoint.assert_not_awaited()
    uow.commit_batch.assert_not_awaited()
