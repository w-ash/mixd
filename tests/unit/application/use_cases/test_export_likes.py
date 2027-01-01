"""What an export of likes sends, and what it says when a service refuses.

``tests/integration/use_cases/test_likes_both_ways.py`` has what it stores.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
import time
from unittest.mock import AsyncMock

from attrs import evolve
import pytest

from src.application.use_cases.export_likes import (
    ExportLikesCommand,
    ExportLikesUseCase,
)
from src.domain.entities import SyncCheckpoint, Track
from src.domain.entities.connector import Connection
from src.domain.entities.likes import LikeResult, LikeToRemove, RemovalResult
from src.domain.entities.preference import TrackPreference
from src.domain.entities.progress import ProgressEmitter
from src.domain.exceptions import ConnectorAuthRequiredError
from tests.fixtures import (
    TEST_USER_ID,
    make_mock_connector_provider,
    make_mock_uow,
    make_tracks,
)

LIKED = LikeResult("liked")
LONG_AGO = datetime(2019, 5, 1, 12, tzinfo=UTC)


class _Writer:
    """Takes likes in batches, and answers each batch with what the test says."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.batches: list[Sequence[Track]] = []
        self.removals: list[Sequence[LikeToRemove]] = []
        self.answer_removal = lambda likes: [RemovalResult("removed")] * len(likes)

    async def add_likes(self, songs: Sequence[Track]) -> list[LikeResult]:
        self.batches.append(songs)
        return self.answer(songs)

    async def remove_likes(self, likes: Sequence[LikeToRemove]) -> list[RemovalResult]:
        self.removals.append(likes)
        return self.answer_removal(likes)


async def _export(
    writer: _Writer,
    *,
    likes: int,
    to_take_back: Sequence[Track] = (),
    limit: int | None = None,
    time_limit: timedelta | None = None,
    clock: Callable[[], float] = time.monotonic,
    emitter: ProgressEmitter | None = None,
):
    """Export a library in which so many songs are liked. Gives the UoW too."""
    provider = make_mock_connector_provider(writer, name="lastfm")
    provider.describe.return_value = evolve(
        provider.describe.return_value, display_name="Last.fm"
    )
    uow = make_mock_uow(connector_provider=provider)
    uow.get_connection_provider().connection = AsyncMock(
        return_value=Connection(state="usable")
    )
    songs = {song.id: song for song in make_tracks(likes)}
    like_repo = uow.get_like_repository()
    like_repo.get_unsynced_likes.return_value = dict.fromkeys(songs, LONG_AGO)
    rated = {
        song: TrackPreference(TEST_USER_ID, song, "star", "manual", LONG_AGO)
        for song in songs
    }
    if to_take_back:
        songs |= {song.id: song for song in to_take_back}
        like_repo.get_likes_to_take_back.side_effect = lambda *_, track_ids=None, **__: (
            [song.id for song in to_take_back] if track_ids is None else [*track_ids]
        )
    preferences = uow.get_preference_repository()
    preferences.count_by_state.return_value = {"star": likes + 30}
    preferences.get_preferences.side_effect = lambda ids, **_: {
        song: rated[song] for song in ids
    }
    uow.get_connector_repository().get_identifiers_on.return_value = {}
    uow.get_checkpoint_repository().get_or_create_sync_checkpoint.return_value = (
        SyncCheckpoint(TEST_USER_ID, "lastfm", "likes_export")
    )
    uow.get_checkpoint_repository().save_sync_checkpoint.side_effect = lambda saved: (
        saved
    )
    uow.get_track_repository().find_tracks_by_ids = AsyncMock(
        side_effect=lambda ids: {song: songs[song] for song in ids}
    )
    result = await ExportLikesUseCase(clock=clock).execute(
        ExportLikesCommand(
            user_id=TEST_USER_ID,
            connector="lastfm",
            max_exports=limit,
            time_limit=time_limit,
        ),
        uow,
        emitter,
    )
    return result, uow


def _stored(uow) -> list[object]:
    """The songs whose like is on record at the service afterwards."""
    calls = uow.get_like_repository().save_track_likes_batch.await_args_list
    return [track_id for call in calls for track_id, _, _ in call.args[0]]


async def test_each_batch_is_kept_before_the_next_is_sent():
    writer = _Writer(lambda songs: [LIKED] * len(songs))

    result, uow = await _export(writer, likes=120)

    assert [len(batch) for batch in writer.batches] == [50, 50, 20]
    assert uow.commit_batch.await_count == 3
    assert result.summary_metrics.get("exported") == 120
    assert result.summary_metrics.get("already_liked") == 30
    assert not result.is_failure


async def test_a_limit_smaller_than_a_batch_sends_no_more():
    """A like is public, and hard to take back."""
    writer = _Writer(lambda songs: [LIKED] * len(songs))

    result, _ = await _export(writer, likes=120, limit=5)

    assert [len(batch) for batch in writer.batches] == [5]
    assert result.summary_metrics.get("candidates") == 120


@pytest.mark.parametrize(
    "refusal", [LikeResult("failed", "No such track"), LikeResult("unsendable")]
)
async def test_a_song_that_is_not_sent_takes_no_place_in_the_limit(refusal):
    answers = iter([[LIKED] * 3 + [refusal] * 2, [LIKED] * 2])
    writer = _Writer(lambda _: next(answers))

    _, uow = await _export(writer, likes=120, limit=5)

    assert [len(batch) for batch in writer.batches] == [5, 2]
    assert len(_stored(uow)) == 5


async def test_each_result_belongs_to_its_song():
    writer = _Writer(lambda _: [LIKED, LikeResult("failed", "No such track"), LIKED])

    result, uow = await _export(writer, likes=3)

    [[first, _, third]] = writer.batches
    assert _stored(uow) == [first.id, third.id]
    assert result.failure_message == (
        "1 of 3 likes failed to export (e.g. No such track)"
    )


@pytest.mark.parametrize("as_a_whole", [False, True])
async def test_an_outage_ends_the_export(as_a_whole: bool):
    """The service is down, so the other likes wait for the next export."""

    def answer(songs: Sequence[Track]) -> list[LikeResult]:
        if len(writer.batches) == 1:
            return [LIKED] * len(songs)
        if as_a_whole:
            raise RuntimeError("503")
        return [LikeResult("failed", "503")] * len(songs)

    writer = _Writer(answer)

    result, uow = await _export(writer, likes=500)

    assert len(writer.batches) == 2
    assert len(_stored(uow)) == 50
    assert result.failure_message == "50 of 100 likes failed to export (e.g. 503)"


async def test_ten_failures_in_a_row_end_the_export_whatever_the_batches():
    """A small limit makes small batches, and one of them can fail by chance."""
    refused = LikeResult("failed", "No such track")
    answers = iter([
        [refused] * 5,
        [LIKED] + [refused] * 4,
        [refused] * 3 + [LikeResult("unsendable")],
        [refused] * 4,
    ])
    writer = _Writer(lambda _: next(answers))

    await _export(writer, likes=120, limit=5)

    assert [len(batch) for batch in writer.batches] == [5, 5, 4, 4]


async def test_songs_that_failed_with_one_request_count_once():
    """One request that fails by chance must not end an export of thousands."""
    unread = LikeResult("failed", "503", shares_request=True)
    answers = iter([[unread] * 50, [LIKED] * 50, [LIKED] * 20])

    result, _ = await _export(_Writer(lambda _: next(answers)), likes=120)

    assert result.summary_metrics.get("exported") == 70


async def test_ten_requests_that_fail_in_a_row_still_end_the_export():
    unread = LikeResult("failed", "503", shares_request=True)
    writer = _Writer(lambda songs: [unread] * len(songs))

    await _export(writer, likes=1000)

    assert len(writer.batches) == 10


async def test_a_like_without_an_answer_takes_a_place_of_the_limit():
    """It can be there, so another one in its place could be one too many."""
    lost = LikeResult("failed", "no answer", may_be_there=True)
    writer = _Writer(lambda songs: [lost] * 2 + [LIKED] * (len(songs) - 2))

    result, _ = await _export(writer, likes=120, limit=5)

    assert [len(batch) for batch in writer.batches] == [5]
    assert result.summary_metrics.get("exported") == 3


async def test_a_batch_that_breaks_may_have_arrived():
    def answer(_: Sequence[Track]) -> list[LikeResult]:
        raise RuntimeError("503")

    writer = _Writer(answer)

    await _export(writer, likes=120, limit=5)

    assert [len(batch) for batch in writer.batches] == [5]


async def test_a_sent_like_has_the_date_of_the_rating():
    """The user liked the song then, not when mixd passed it on."""
    _, uow = await _export(_Writer(lambda songs: [LIKED] * len(songs)), likes=1)

    [call] = uow.get_like_repository().save_track_likes_batch.await_args_list
    assert [liked_at for _, _, liked_at in call.args[0]] == [LONG_AGO]


async def test_an_export_that_runs_out_of_time_ends_in_good_order():
    """The next run sends the rest, so nothing has failed."""
    now = 0.0

    def answer(songs: Sequence[Track]) -> list[LikeResult]:
        nonlocal now
        now += 40
        return [LIKED] * len(songs)

    writer = _Writer(answer)

    result, uow = await _export(
        writer, likes=500, time_limit=timedelta(seconds=60), clock=lambda: now
    )

    assert len(writer.batches) == 2
    assert result.summary_metrics.get("exported") == 100
    assert result.summary_metrics.get("waiting") == 400
    assert not result.is_failure
    uow.get_checkpoint_repository().save_sync_checkpoint.assert_awaited_once()


async def test_songs_that_cant_be_sent_are_no_outage():
    """mixd knows too little to name them, so the service was never asked."""
    answers = iter([[LikeResult("unsendable")] * 50, [LIKED] * 10])

    result, _ = await _export(_Writer(lambda _: next(answers)), likes=60)

    assert result.summary_metrics.get("exported") == 10
    assert not result.is_failure


async def test_an_export_with_nothing_to_send_has_run():
    """The card says when the last sync was."""
    began = datetime.now(UTC)

    _, uow = await _export(_Writer(lambda _: []), likes=0)

    checkpoints = uow.get_checkpoint_repository()
    saved = checkpoints.save_sync_checkpoint.await_args.args[0]
    assert saved.last_timestamp >= began


async def test_the_progress_counts_what_arrived():
    """The bar of an export whose first songs are refused must not be full."""
    refused = LikeResult("failed", "No such track")
    answers = iter([[LIKED] * 3 + [refused] * 2, [LIKED] * 2])
    emitter = AsyncMock(spec=ProgressEmitter)
    emitter.start_operation.return_value = "export"

    await _export(_Writer(lambda _: next(answers)), likes=120, limit=5, emitter=emitter)

    events = [call.args[0] for call in emitter.emit_progress.await_args_list]
    assert [(event.current, event.total) for event in events] == [(0, 5), (3, 5)]


async def test_a_dead_sign_in_ends_the_export():
    """Each further batch would ask the service again with the same dead key."""

    def refuse(_: Sequence[Track]) -> list[LikeResult]:
        raise ConnectorAuthRequiredError("lastfm")

    writer = _Writer(refuse)

    with pytest.raises(ConnectorAuthRequiredError):
        await _export(writer, likes=120)
    assert len(writer.batches) == 1


async def test_a_limit_holds_back_no_removal():
    writer = _Writer(lambda songs: [LIKED] * len(songs))

    result, _ = await _export(writer, likes=9, to_take_back=make_tracks(60), limit=5)

    assert [len(batch) for batch in writer.removals] == [50, 10]
    assert [len(batch) for batch in writer.batches] == [5]
    assert result.summary_metrics.get("taken_back") == 60
    assert result.summary_metrics.get("exported") == 5


async def test_an_outage_ends_the_removals_and_keeps_every_mark():
    def refuse(likes: Sequence[LikeToRemove]) -> list[RemovalResult]:
        return [RemovalResult("failed", "503")] * len(likes)

    writer = _Writer(lambda _: [])
    writer.answer_removal = refuse

    result, uow = await _export(writer, likes=0, to_take_back=make_tracks(120))

    assert len(writer.removals) == 1
    [call] = uow.get_like_repository().mark_taken_back.await_args_list
    assert call.args[0] == []
    assert result.failure_message == "50 of 50 likes could not be taken back (e.g. 503)"


async def test_a_dead_sign_in_takes_nothing_back():
    def refuse(_: Sequence[LikeToRemove]) -> list[RemovalResult]:
        raise ConnectorAuthRequiredError("lastfm")

    writer = _Writer(lambda _: [])
    writer.answer_removal = refuse

    with pytest.raises(ConnectorAuthRequiredError):
        await _export(writer, likes=5, to_take_back=make_tracks(2))
    assert writer.batches == []
