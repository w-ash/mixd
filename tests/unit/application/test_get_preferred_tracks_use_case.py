"""What the source of rated tracks asks for, and what it gives.

``tests/integration/repositories/test_track_preference_repository.py`` has the order and the
ratings of the query.
"""

import pytest

from src.application.use_cases.get_preferred_tracks import (
    GetPreferredTracksCommand,
    GetPreferredTracksUseCase,
)
from src.domain.repositories.preference import RatedTracks
from tests.fixtures.factories import make_tracks
from tests.fixtures.mocks import make_mock_uow


@pytest.mark.parametrize(
    "wrong",
    [
        {"states": ()},
        {"states": ("star", "liked")},
        {"states": ("star",), "limit": 0},
        {"states": ("star",), "sort_by": "liked_at_desc"},
    ],
    ids=["no rating", "an unknown rating", "a limit below one", "an unknown order"],
)
def test_a_wrong_choice_is_refused(wrong: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        GetPreferredTracksCommand(user_id="u", **wrong)


async def test_the_tracks_keep_the_order_and_the_total_counts_all() -> None:
    first, second, deleted = make_tracks(3)
    uow = make_mock_uow()
    uow.get_preference_repository().list_rated.return_value = RatedTracks(
        [second.id, deleted.id, first.id], total=40
    )
    # Another run deleted one of them since.
    uow.get_track_repository().find_tracks_by_ids.return_value = {
        first.id: first,
        second.id: second,
    }

    result = await GetPreferredTracksUseCase().execute(
        GetPreferredTracksCommand(
            user_id="u", states=("yah", "star"), limit=3, sort_by="title_asc"
        ),
        uow,
    )

    assert result.tracklist.tracks == [second, first]
    assert result.total_available == 40
    uow.get_preference_repository().list_rated.assert_awaited_once_with(
        ("yah", "star"), user_id="u", sort_by="title_asc", limit=3
    )
