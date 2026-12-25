"""What an export of likes sends, and what it says when a service refuses.

``tests/integration/use_cases/test_likes_both_ways.py`` has what it stores.
"""

from collections.abc import Sequence
from unittest.mock import AsyncMock

from attrs import evolve
import pytest

from src.application.use_cases.export_likes import (
    ExportLikesCommand,
    ExportLikesUseCase,
)
from src.domain.entities import Track, TrackLike
from src.domain.entities.likes import LikeResult
from src.domain.exceptions import ConnectorAuthRequiredError
from tests.fixtures import (
    TEST_USER_ID,
    make_mock_connector_provider,
    make_mock_uow,
    make_tracks,
)

LIKED = LikeResult("liked")


class _Writer:
    """Takes likes in batches, and answers each batch with what the test says."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.batches: list[Sequence[Track]] = []

    async def add_likes(self, songs: Sequence[Track]) -> list[LikeResult]:
        self.batches.append(songs)
        return self.answer(songs)


async def _export(writer: _Writer, *, likes: int, limit: int | None = None):
    """Export a library in which so many songs are liked. Gives the UoW too."""
    provider = make_mock_connector_provider(writer, name="lastfm")
    provider.describe.return_value = evolve(
        provider.describe.return_value, display_name="Last.fm"
    )
    uow = make_mock_uow(connector_provider=provider)
    songs = {song.id: song for song in make_tracks(likes)}
    like_repo = uow.get_like_repository()
    like_repo.get_unsynced_likes.return_value = [
        TrackLike(track_id=song, service="mixd", user_id=TEST_USER_ID) for song in songs
    ]
    like_repo.count_liked_tracks.return_value = likes + 30
    uow.get_track_repository().find_tracks_by_ids = AsyncMock(
        side_effect=lambda ids: {song: songs[song] for song in ids}
    )
    result = await ExportLikesUseCase().execute(
        ExportLikesCommand(user_id=TEST_USER_ID, connector="lastfm", max_exports=limit),
        uow,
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
    """The same songs come first at each export, so a limit would never pass them."""
    answers = iter([[refusal] * 5, [LIKED] * 3 + [refusal] * 2, [LIKED] * 2])
    writer = _Writer(lambda _: next(answers))

    _, uow = await _export(writer, likes=120, limit=5)

    assert [len(batch) for batch in writer.batches] == [5, 5, 2]
    assert len(_stored(uow)) == 5


async def test_each_result_belongs_to_its_song():
    writer = _Writer(lambda _: [LIKED, LikeResult("failed", "No such track"), LIKED])

    result, uow = await _export(writer, likes=3)

    [[first, _, third]] = writer.batches
    assert _stored(uow) == [first.id, third.id]
    assert result.failure_message == (
        "1 of 3 likes failed to export (e.g. No such track)"
    )


async def test_a_batch_that_fails_as_a_whole_costs_only_itself():
    def answer(songs: Sequence[Track]) -> list[LikeResult]:
        if len(songs) == 50:
            raise RuntimeError("429")
        return [LIKED] * len(songs)

    result, uow = await _export(_Writer(answer), likes=60)

    assert len(_stored(uow)) == 10
    assert result.summary_metrics.get("errors") == 50
    assert result.failure_message == "50 of 60 likes failed to export (e.g. 429)"


async def test_a_dead_sign_in_ends_the_export():
    """Each further batch would ask the service again with the same dead key."""

    def refuse(_: Sequence[Track]) -> list[LikeResult]:
        raise ConnectorAuthRequiredError("lastfm")

    writer = _Writer(refuse)

    with pytest.raises(ConnectorAuthRequiredError):
        await _export(writer, likes=120)
    assert len(writer.batches) == 1
