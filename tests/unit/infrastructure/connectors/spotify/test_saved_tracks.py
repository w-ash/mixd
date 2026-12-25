"""Reading a page of the user's Spotify likes."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from src.infrastructure.connectors.spotify.operations import (
    SpotifyOperations,
    SpotifyPaginationError,
)


def _operations(answer: dict[str, object] | None) -> SpotifyOperations:
    client = AsyncMock()
    client.get_saved_tracks.return_value = answer
    return SpotifyOperations(client)


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"total": 3000},
        {"total": 3000, "items": None},
        {"total": 3000, "items": []},
    ],
    ids=["no answer", "no items", "items is null", "empty before the end"],
)
async def test_a_page_that_cant_be_read_is_not_the_end_of_the_list(answer):
    """The import would count as complete, and never read the older likes."""
    with pytest.raises(SpotifyPaginationError, match="offset 1000"):
        await _operations(answer).read_saved_tracks("1000")


@pytest.mark.parametrize("total", [0, 1000, None])
async def test_an_empty_page_at_the_end_is_the_end(total: int | None):
    page = await _operations({"total": total, "items": []}).read_saved_tracks("1000")

    assert (list(page.songs), page.cursor, page.total) == ([], None, total)


def _item(
    track: object, added_at: object = "2026-05-01T10:00:00Z"
) -> dict[str, object]:
    return {"added_at": added_at, "track": track}


async def test_a_song_that_cant_be_read_costs_only_itself():
    """Its page is read at every import, so an error would end each one there."""
    creep = {"id": "creep", "name": "Creep", "artists": []}
    answer = {
        "total": 4,
        "items": [
            _item({"id": None, "name": None}),
            _item(creep),
            _item(None),
            "no item at all",
        ],
    }

    page = await _operations(answer).read_saved_tracks(None)

    assert [like.song.title for like in page.songs] == ["Creep"]
    liked_at = datetime(2026, 5, 1, 10, tzinfo=UTC)
    assert page.unreadable == (liked_at, liked_at, None)


async def test_a_like_date_without_an_offset_is_in_utc():
    """Dates with and without one can't be compared, and the import compares them."""
    song = _item({"id": "creep", "name": "Creep"}, "2026-05-01T10:00:00")

    page = await _operations({"total": 1, "items": [song]}).read_saved_tracks(None)

    assert page.songs[0].liked_at == datetime(2026, 5, 1, 10, tzinfo=UTC)
