"""The checkpoint status of every sync target."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from src.application.use_cases._shared.sync_targets import sync_targets
from src.application.use_cases.sync_checkpoints import (
    GetSyncCheckpointStatusCommand,
    GetSyncCheckpointStatusUseCase,
)
from src.domain.entities import SyncCheckpoint
from tests.fixtures import make_mock_uow


@pytest.fixture
def mock_uow():
    uow = make_mock_uow()
    uow.get_checkpoint_repository().list_for_user = AsyncMock(
        return_value=[
            SyncCheckpoint(
                user_id="u",
                service="spotify",
                entity_type="likes",
                last_timestamp=datetime(2026, 8, 1, tzinfo=UTC),
            ),
            SyncCheckpoint(user_id="u", service="lastfm", entity_type="likes_export"),
        ]
    )
    uow.get_like_repository().count_liked_tracks_by_service = AsyncMock(
        return_value={"spotify": 42, "lastfm": 7}
    )
    uow.get_like_repository().count_likes_to_send = AsyncMock(
        side_effect=lambda ratings, **_: dict.fromkeys(ratings, 312)
    )
    uow.get_like_repository().count_likes_to_take_back = AsyncMock(
        side_effect=lambda ratings, **_: dict.fromkeys(ratings, 4)
    )
    return uow


async def test_an_export_says_how_many_likes_it_sends_and_takes_back(mock_uow) -> None:
    """The user reads it before they turn the export on, so also before a first run."""
    mock_uow.get_checkpoint_repository().list_for_user.return_value = []

    statuses = await GetSyncCheckpointStatusUseCase().execute(
        GetSyncCheckpointStatusCommand("u"), mock_uow
    )

    assert {s.target: s.unsent_count for s in statuses if s.unsent_count} == {
        "apple:likes_export": 312,
        "lastfm:likes_export": 312,
        "spotify:likes_export": 312,
    }
    assert {s.target for s in statuses if s.to_take_back_count == 4} == {
        "apple:likes_export",
        "lastfm:likes_export",
        "spotify:likes_export",
    }
    assert {s.to_take_back_count for s in statuses} == {4, None}


async def test_each_kind_of_count_is_one_query_for_all_targets(mock_uow) -> None:
    statuses = await GetSyncCheckpointStatusUseCase().execute(
        GetSyncCheckpointStatusCommand("u"), mock_uow
    )

    checkpoints = mock_uow.get_checkpoint_repository()
    checkpoints.list_for_user.assert_awaited_once_with("u")
    checkpoints.get_sync_checkpoint.assert_not_awaited()
    likes = mock_uow.get_like_repository()
    likes.count_liked_tracks_by_service.assert_awaited_once()
    likes.count_likes_to_send.assert_awaited_once()
    likes.count_likes_to_take_back.assert_awaited_once()
    assert [s.target for s in statuses] == list(sync_targets())


async def test_likes_are_counted_only_where_a_sync_ran(mock_uow) -> None:
    statuses = await GetSyncCheckpointStatusUseCase().execute(
        GetSyncCheckpointStatusCommand("u"), mock_uow
    )

    assert {s.target: s.local_count for s in statuses if s.local_count} == {
        "spotify:likes": 42,
        "lastfm:likes_export": 7,
    }


async def test_one_target_can_be_asked_for(mock_uow) -> None:
    [status] = await GetSyncCheckpointStatusUseCase().execute(
        GetSyncCheckpointStatusCommand("u", target="spotify:likes"), mock_uow
    )

    assert status.has_previous_sync is True
    with pytest.raises(ValueError, match="unknown sync target"):
        await GetSyncCheckpointStatusUseCase().execute(
            GetSyncCheckpointStatusCommand("u", target="spotify:hearts"), mock_uow
        )
