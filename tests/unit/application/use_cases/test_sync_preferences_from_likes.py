"""Unit tests for SyncPreferencesFromLikesUseCase.

Tests the likes→preferences sync logic: what a like is worth, source priority, idempotency, timestamp preservation,
and batch-write semantics.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid7

from attrs import evolve

from src.application.use_cases.sync_preferences_from_likes import (
    SyncPreferencesFromLikesCommand,
    SyncPreferencesFromLikesUseCase,
)
from src.domain.entities.connector import LikeTraits
from src.domain.entities.track import TrackLike
from src.infrastructure.connectors.discovery import describe_connector
from tests.fixtures import make_mock_uow, make_track_preference


def _cmd(user_id: str = "default") -> SyncPreferencesFromLikesCommand:
    return SyncPreferencesFromLikesCommand(user_id=user_id)


def _like(track_id=None, service="spotify", liked_at=None) -> TrackLike:
    return TrackLike(
        track_id=track_id or uuid7(),
        service=service,
        user_id="default",
        liked_at=liked_at or datetime(2024, 6, 15, tzinfo=UTC),
    )


def _uow_with_likes(
    spotify: list[TrackLike],
    lastfm: list[TrackLike],
    existing: dict | None = None,
    *,
    apple: Sequence[TrackLike] = (),
):
    """Build a mock UoW with prewired likes + existing preferences."""
    uow = make_mock_uow()
    likes = {"spotify": spotify, "lastfm": lastfm, "apple": apple}
    uow.get_like_repository().get_all_liked_tracks = AsyncMock(
        side_effect=lambda service, *, user_id: likes[service]
    )
    uow.get_preference_repository().get_preferences.return_value = existing or {}
    return uow


def _with_starring_lastfm() -> SyncPreferencesFromLikesUseCase:
    """The use case, if mixd read loves and each was worth a star."""
    lastfm = describe_connector("lastfm")
    return SyncPreferencesFromLikesUseCase(
        catalog=MagicMock(
            list_descriptors=lambda: [
                describe_connector("spotify"),
                evolve(lastfm, likes=LikeTraits(worth="star")),
            ]
        )
    )


def _written_prefs(uow):
    """Return the list of preferences passed to set_preferences (or [])."""
    call = uow.get_preference_repository().set_preferences.call_args
    return list(call[0][0]) if call else []


def _written_pref_by_track(uow) -> dict[UUID, object]:
    return {p.track_id: p for p in _written_prefs(uow)}


class TestNewPreferences:
    """Tracks with likes but no existing preference."""

    async def test_spotify_like_creates_yah(self) -> None:
        tid = uuid7()
        uow = _uow_with_likes([_like(tid, "spotify")], [])

        result = await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        assert result.created == 1
        pref = _written_pref_by_track(uow)[tid]
        assert pref.state == "yah"
        assert pref.source == "service_import"

    async def test_a_like_that_went_on_to_lastfm_stays_yah(self) -> None:
        """The love is mixd's own copy, and says nothing new about the user."""
        both, only_loved = uuid7(), uuid7()
        uow = _uow_with_likes(
            [_like(both, "spotify")],
            [_like(both, "lastfm"), _like(only_loved, "lastfm")],
        )

        result = await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        assert result.created == 1
        [pref] = _written_prefs(uow)
        assert (pref.track_id, pref.state) == (both, "yah")

    async def test_the_service_where_a_like_is_worth_more_wins(self) -> None:
        tid = uuid7()
        uow = _uow_with_likes([_like(tid, "spotify")], [_like(tid, "lastfm")])

        result = await _with_starring_lastfm().execute(_cmd(), uow)

        assert result.created == 1
        assert _written_pref_by_track(uow)[tid].state == "star"


class TestSourcePriority:
    """Existing preferences with different sources."""

    async def test_playlist_assignment_not_overwritten(self) -> None:
        tid = uuid7()
        existing = make_track_preference(
            track_id=tid, state="yah", source="playlist_assignment"
        )
        uow = _uow_with_likes([_like(tid, "spotify")], [], {tid: existing})

        result = await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        assert result.skipped == 1
        uow.get_preference_repository().set_preferences.assert_not_called()


class TestSameSourceUpgrade:
    """Existing service_import preference upgrades; the downgrade rule is domain-tested."""

    async def test_yah_upgraded_to_star(self) -> None:
        tid = uuid7()
        existing = make_track_preference(
            track_id=tid, state="yah", source="service_import"
        )
        uow = _uow_with_likes([], [_like(tid, "lastfm")], {tid: existing})

        result = await _with_starring_lastfm().execute(_cmd(), uow)

        assert result.upgraded == 1
        assert _written_pref_by_track(uow)[tid].state == "star"


class TestIdempotency:
    """Re-running sync with unchanged data is a no-op."""

    async def test_same_state_same_source_skips(self) -> None:
        tid = uuid7()
        existing = make_track_preference(
            track_id=tid, state="yah", source="service_import"
        )
        uow = _uow_with_likes([_like(tid, "spotify")], [], {tid: existing})

        result = await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        assert result.skipped == 1
        uow.get_preference_repository().set_preferences.assert_not_called()
        uow.get_preference_repository().add_events.assert_not_called()


class TestTimestampPreservation:
    """preferred_at must come from the source liked_at, not datetime.now."""

    async def test_preferred_at_equals_source_liked_at(self) -> None:
        tid = uuid7()
        source_time = datetime(2019, 3, 22, tzinfo=UTC)
        uow = _uow_with_likes([_like(tid, "spotify", liked_at=source_time)], [])

        await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        pref = _written_pref_by_track(uow)[tid]
        assert pref.preferred_at == source_time

        event = uow.get_preference_repository().add_events.call_args[0][0][0]
        assert event.preferred_at == source_time

    async def test_the_earliest_of_equal_likes_gives_the_date(self) -> None:
        """A heart is dated when mixd imports or sends it, maybe years later."""
        tid = uuid7()
        liked, sent_on = (
            datetime(2019, 5, 1, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
        )
        uow = _uow_with_likes(
            [_like(tid, "spotify", liked)], [], apple=[_like(tid, "apple", sent_on)]
        )

        await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        assert _written_pref_by_track(uow)[tid].preferred_at == liked


class TestBatchWrites:
    """Multiple changed tracks produce exactly one set_preferences + one add_events call."""

    async def test_many_tracks_one_write_each(self) -> None:
        likes = [_like(uuid7(), "spotify") for _ in range(20)]
        uow = _uow_with_likes(likes, [])

        result = await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        assert result.created == 20
        pref_repo = uow.get_preference_repository()
        assert pref_repo.set_preferences.call_count == 1
        assert pref_repo.add_events.call_count == 1
        assert len(_written_prefs(uow)) == 20
        events_call = pref_repo.add_events.call_args
        assert len(events_call[0][0]) == 20


class TestNoLikes:
    """No likes to sync."""

    async def test_empty_likes_returns_zeros(self) -> None:
        uow = _uow_with_likes([], [])

        result = await SyncPreferencesFromLikesUseCase().execute(_cmd(), uow)

        assert result.created == 0
        assert result.upgraded == 0
        assert result.skipped == 0
        uow.get_preference_repository().set_preferences.assert_not_called()
