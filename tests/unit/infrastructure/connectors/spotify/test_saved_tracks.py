"""Reading a page of the user's Spotify likes."""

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
