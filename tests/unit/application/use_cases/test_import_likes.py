"""What an import of likes keeps when something goes wrong half-way.

``tests/integration/use_cases/test_likes_both_ways.py`` has what it reads and stores.
"""

import asyncio
from datetime import UTC, datetime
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
from src.domain.entities.connector import LikeTraits
from src.domain.entities.likes import LikedSong, LikesPage
from tests.fixtures import (
    TEST_USER_ID,
    make_connector_track,
    make_mock_connector_provider,
    make_mock_uow,
    make_track,
)

LAST_COMPLETE = datetime(2026, 12, 1, tzinfo=UTC)


class _LockNotAvailable(Exception):
    sqlstate = "55P03"


def _page(number: int, *, cursor: str | None = "next") -> LikesPage:
    """Five likes, all newer than the last complete import."""
    return LikesPage(
        [
            LikedSong(
                make_connector_track(f"sp-{number}-{i}"),
                datetime(2026, 12, 20, tzinfo=UTC),
            )
            for i in range(5)
        ],
        cursor=cursor,
        total=15,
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
    uow.get_connector_repository().find_tracks_by_connectors.return_value = {}
    uow.get_like_repository().get_liked_status_batch.return_value = {}
    stored = [
        SyncCheckpoint(
            user_id=TEST_USER_ID,
            service="spotify",
            entity_type="likes",
            cursor=LAST_COMPLETE.isoformat(),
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


async def _import(uow, *answers: object) -> OperationResult:
    reader = uow.get_service_connector_provider().get_connector("spotify")
    reader.get_likes.side_effect = answers
    with patch("src.application.use_cases.import_likes.complete_after_import"):
        return await ImportLikesUseCase().execute(
            ImportLikesCommand(user_id=TEST_USER_ID, connector="spotify"), uow
        )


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
        await _import(uow, _page(1), _page(2, cursor=None))

    first, last = _marks(uow)
    assert first == LAST_COMPLETE.isoformat()
    # A minute before it began, for a service whose clock is behind.
    assert 59 < (began - datetime.fromisoformat(last)).total_seconds() <= 60


async def test_one_bad_song_costs_itself_and_keeps_the_mark(uow):
    with _ingest(refuses="sp-1-2"):
        result = await _import(uow, _page(1), _page(2, cursor=None))

    assert result.summary_metrics.get("imported") == 9
    assert result.summary_metrics.get("failed") == 1
    # The next import reads this far back again, and tries the song once more.
    assert set(_marks(uow)) == {LAST_COMPLETE.isoformat()}


@pytest.mark.parametrize(
    ("then_refuses", "moves"),
    [("sp-1-2", True), ("sp-2-4", False)],
    ids=["the same song", "another song"],
)
async def test_a_song_that_fails_again_no_longer_keeps_the_mark(
    uow, then_refuses: str, moves: bool
):
    """Else one song that can't be stored makes every import read the whole list."""
    for refuses in ("sp-1-2", then_refuses):
        with _ingest(refuses=refuses):
            await _import(uow, _page(1), _page(2, cursor=None))

    assert (_marks(uow)[-1] != LAST_COMPLETE.isoformat()) is moves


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
        await _import(uow, _page(1, cursor=None))

    assert _marks(uow) == []
    uow.commit_batch.assert_not_awaited()
