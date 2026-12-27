"""Looking up many ids: what was found stays, whatever comes after it."""

from src.application.use_cases._shared.service_ids import with_service_ids
from tests.fixtures import make_mock_uow, make_track
from tests.fixtures.service_playlists import SongSearch


async def _look_up(search: SongSearch, count: int):
    uow = make_mock_uow()
    search.answer_for(uow)
    asked_at_commit: list[int] = []
    uow.commit_batch.side_effect = lambda: asked_at_commit.append(len(search.asked))
    songs = [
        make_track(title=f"Song {n}", isrc=f"GBAYE{n:07d}", duration_ms=200_000)
        for n in range(count)
    ]
    found = await with_service_ids(songs, "newfm", object(), uow, user_id="u1")
    return songs, found, asked_at_commit


async def test_each_batch_is_stored_before_the_next_one_is_asked_for():
    """A run that is stopped half-way begins there the next time."""
    search = SongSearch(has={f"Song {n}": f"id{n}" for n in range(120)})

    songs, found, asked_at_commit = await _look_up(search, 120)

    assert [len(batch) for batch in search.asked] == [50, 50, 20]
    assert asked_at_commit == [1, 2, 3]
    assert [song.id for song in found.songs] == [song.id for song in songs]
    assert [song.connector_track_identifiers["newfm"] for song in found.songs] == [
        f"id{n}" for n in range(120)
    ]


async def test_a_service_that_answers_nothing_is_not_asked_for_the_rest():
    """Each request waits and tries again, so thousands of them take hours."""
    search = SongSearch(down=True)

    songs, found, _ = await _look_up(search, 500)

    assert len(search.asked) == 3
    assert found.unanswered.keys() == {song.id for song in songs}
