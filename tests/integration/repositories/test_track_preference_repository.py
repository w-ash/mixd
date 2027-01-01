"""Integration tests for TrackPreferenceRepository.

Tests real database operations for the preference system — batch upsert,
batch delete, event logging, constraint enforcement — using the db_session
fixture with testcontainers PostgreSQL.
"""

from datetime import UTC, datetime
from unittest.mock import ANY
from uuid import UUID, uuid7

from attrs import evolve
import pytest
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities.preference import PreferenceEvent
from src.infrastructure.persistence.database.models import DBTrack
from src.infrastructure.persistence.repositories.track.preferences import (
    TrackPreferenceRepository,
)
from tests.fixtures import make_track_preference, seed_db_track
from tests.fixtures.db_seeds import seed_many_tracks
from tests.fixtures.tenants import PREDICATE, TEST_USER_ID


class TestSetPreferences:
    """Batch upsert semantics."""

    async def test_create_single_preference(self, db_session: AsyncSession) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)

        pref = make_track_preference(
            track_id=track.id,
            state="star",
            preferred_at=datetime.now(UTC),
        )
        await repo.set_preferences([pref], user_id=TEST_USER_ID)

        fetched = await repo.get_preferences([track.id], user_id=TEST_USER_ID)
        assert fetched == {track.id: evolve(pref, updated_at=ANY)}

    async def test_batch_create(self, db_session: AsyncSession) -> None:
        tracks = [await seed_db_track(db_session) for _ in range(3)]
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        prefs = [
            make_track_preference(
                track_id=t.id,
                state=state,
                preferred_at=now,
            )
            for t, state in zip(tracks, ["star", "yah", "nah"], strict=True)
        ]
        await repo.set_preferences(prefs, user_id=TEST_USER_ID)

        fetched = await repo.get_preferences(
            [t.id for t in tracks], user_id=TEST_USER_ID
        )
        assert {p.state for p in fetched.values()} == {"star", "yah", "nah"}

    async def test_empty_batch_sends_nothing(
        self, db_session: AsyncSession, captured_sql: list[str]
    ) -> None:
        await TrackPreferenceRepository(db_session).set_preferences(
            [], user_id=TEST_USER_ID
        )
        assert captured_sql == []

    async def test_upsert_updates_state(self, db_session: AsyncSession) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        pref1 = make_track_preference(
            track_id=track.id,
            state="hmm",
            preferred_at=now,
        )
        await repo.set_preferences([pref1], user_id=TEST_USER_ID)

        pref2 = make_track_preference(
            track_id=track.id,
            state="star",
            preferred_at=now,
        )
        await repo.set_preferences([pref2], user_id=TEST_USER_ID)

        fetched = await repo.get_preferences([track.id], user_id=TEST_USER_ID)
        assert fetched[track.id].state == "star"

    async def test_full_batch_is_one_statement(
        self, db_session: AsyncSession, captured_sql: list[str]
    ) -> None:
        """15,000 rows need more than PostgreSQL's 65535 parameters if each value
        is a parameter."""
        track_ids = await seed_many_tracks(db_session, 15_000)
        repo = TrackPreferenceRepository(db_session)
        captured_sql.clear()

        await repo.set_preferences(
            [make_track_preference(track_id=tid) for tid in track_ids],
            user_id=TEST_USER_ID,
        )

        assert len(captured_sql) == 1
        assert await repo.count_by_state(user_id=TEST_USER_ID) == {"yah": 15_000}


class TestMultiUser:
    """Multi-user isolation for preferences."""

    @pytest.mark.owner_role(PREDICATE)
    async def test_different_users_same_track(self, db_session: AsyncSession) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        await repo.set_preferences(
            [
                make_track_preference(
                    user_id="alice",
                    track_id=track.id,
                    state="star",
                    preferred_at=now,
                )
            ],
            user_id="alice",
        )
        await repo.set_preferences(
            [
                make_track_preference(
                    user_id="bob",
                    track_id=track.id,
                    state="nah",
                    preferred_at=now,
                )
            ],
            user_id="bob",
        )

        alice = await repo.get_preferences([track.id], user_id="alice")
        bob = await repo.get_preferences([track.id], user_id="bob")

        assert alice[track.id].state == "star"
        assert bob[track.id].state == "nah"


class TestRemovePreferences:
    """Batch removal."""

    async def test_remove_existing(self, db_session: AsyncSession) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)

        await repo.set_preferences(
            [
                make_track_preference(
                    track_id=track.id,
                    state="yah",
                    preferred_at=datetime.now(UTC),
                )
            ],
            user_id=TEST_USER_ID,
        )
        removed = await repo.remove_preferences([track.id], user_id=TEST_USER_ID)

        assert removed == 1
        fetched = await repo.get_preferences([track.id], user_id=TEST_USER_ID)
        assert fetched == {}

    async def test_remove_nonexistent(self, db_session: AsyncSession) -> None:
        repo = TrackPreferenceRepository(db_session)
        removed = await repo.remove_preferences([uuid7()], user_id=TEST_USER_ID)
        assert removed == 0

    async def test_remove_empty_batch(self, db_session: AsyncSession) -> None:
        repo = TrackPreferenceRepository(db_session)
        removed = await repo.remove_preferences([], user_id=TEST_USER_ID)
        assert removed == 0


class TestTrackDelete:
    """ON DELETE RESTRICT: a preference is the user's work, so it blocks the delete."""

    async def test_a_track_with_a_preference_cannot_be_deleted(
        self, db_session: AsyncSession
    ) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        await repo.set_preferences(
            [
                make_track_preference(
                    track_id=track.id,
                    state="star",
                    preferred_at=now,
                )
            ],
            user_id=TEST_USER_ID,
        )
        await repo.add_events(
            [
                PreferenceEvent(
                    user_id=TEST_USER_ID,
                    track_id=track.id,
                    old_state=None,
                    new_state="star",
                    source="manual",
                    preferred_at=now,
                )
            ],
            user_id=TEST_USER_ID,
        )

        with pytest.raises(IntegrityError, match="still referenced"):
            async with db_session.begin_nested():
                await db_session.execute(delete(DBTrack).where(DBTrack.id == track.id))

        fetched = await repo.get_preferences([track.id], user_id=TEST_USER_ID)
        assert fetched[track.id].state == "star"


class TestCountByState:
    async def test_mixed_states(self, db_session: AsyncSession) -> None:
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        prefs = []
        for state, count in [("star", 3), ("yah", 2), ("nah", 1)]:
            for _ in range(count):
                track = await seed_db_track(db_session)
                prefs.append(
                    make_track_preference(
                        track_id=track.id,
                        state=state,
                        preferred_at=now,
                    )
                )
        await repo.set_preferences(prefs, user_id=TEST_USER_ID)

        counts = await repo.count_by_state(user_id=TEST_USER_ID)
        assert counts.get("star") == 3
        assert counts.get("yah") == 2
        assert counts.get("nah") == 1


class TestAddEvents:
    """Batch event logging."""

    async def test_event_preserves_source_timestamp(
        self, db_session: AsyncSession
    ) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)
        source_time = datetime(2024, 3, 15, tzinfo=UTC)

        events = [
            PreferenceEvent(
                user_id=TEST_USER_ID,
                track_id=track.id,
                old_state=None,
                new_state="yah",
                source="service_import",
                preferred_at=source_time,
            )
        ]
        result = await repo.add_events(events, user_id=TEST_USER_ID)

        assert len(result) == 1
        assert result[0].preferred_at == source_time
        assert result[0].old_state is None
        assert result[0].new_state == "yah"

    async def test_nullable_new_state_for_removal(
        self, db_session: AsyncSession
    ) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)

        result = await repo.add_events(
            [
                PreferenceEvent(
                    user_id=TEST_USER_ID,
                    track_id=track.id,
                    old_state="yah",
                    new_state=None,
                    source="manual",
                    preferred_at=datetime.now(UTC),
                )
            ],
            user_id=TEST_USER_ID,
        )

        assert result[0].new_state is None

    async def test_batch_insert(self, db_session: AsyncSession) -> None:
        track = await seed_db_track(db_session)
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        events = [
            PreferenceEvent(
                user_id=TEST_USER_ID,
                track_id=track.id,
                old_state=None,
                new_state=state,
                source="manual",
                preferred_at=now,
            )
            for state in ("hmm", "yah", "star")
        ]
        result = await repo.add_events(events, user_id=TEST_USER_ID)
        assert len(result) == 3


class TestGetPreferences:
    async def test_returns_dict_by_track_id(self, db_session: AsyncSession) -> None:
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        tracks = [await seed_db_track(db_session) for _ in range(3)]
        prefs = [
            make_track_preference(
                track_id=t.id,
                state=state,
                preferred_at=now,
            )
            for t, state in zip(tracks, ["hmm", "yah", "star"], strict=True)
        ]
        await repo.set_preferences(prefs, user_id=TEST_USER_ID)

        result = await repo.get_preferences(
            [t.id for t in tracks], user_id=TEST_USER_ID
        )

        assert len(result) == 3
        assert result[tracks[0].id].state == "hmm"
        assert result[tracks[2].id].state == "star"

    async def test_empty_input(self, db_session: AsyncSession) -> None:
        repo = TrackPreferenceRepository(db_session)
        assert await repo.get_preferences([], user_id=TEST_USER_ID) == {}


class TestListByState:
    async def test_filters_correctly(self, db_session: AsyncSession) -> None:
        repo = TrackPreferenceRepository(db_session)
        now = datetime.now(UTC)

        prefs = []
        for state in ["star", "star", "nah"]:
            track = await seed_db_track(db_session)
            prefs.append(
                make_track_preference(
                    track_id=track.id,
                    state=state,
                    preferred_at=now,
                )
            )
        await repo.set_preferences(prefs, user_id=TEST_USER_ID)

        stars = await repo.list_by_state("star", user_id=TEST_USER_ID)
        assert len(stars) == 2
        assert all(p.state == "star" for p in stars)


class TestListRated:
    @pytest.fixture
    async def rated(self, db_session: AsyncSession) -> dict[str, UUID]:
        """Four songs, rated in the order D, C, B, A."""
        repo = TrackPreferenceRepository(db_session)
        ids: dict[str, UUID] = {}
        for day, (title, state) in enumerate(
            [("D", "star"), ("C", "yah"), ("B", "skip"), ("A", "star")], start=1
        ):
            track = await seed_db_track(db_session, title=title)
            ids[title] = track.id
            preference = make_track_preference(
                track_id=track.id,
                state=state,
                preferred_at=datetime(2024, 1, day, tzinfo=UTC),
            )
            await repo.set_preferences([preference], user_id=TEST_USER_ID)
        return ids

    @pytest.mark.parametrize(
        ("sort_by", "order"),
        [("rated_at_desc", "ACD"), ("rated_at_asc", "DCA"), ("title_asc", "ACD")],
    )
    async def test_the_chosen_ratings_come_in_the_chosen_order(
        self, db_session: AsyncSession, rated: dict[str, UUID], sort_by, order: str
    ) -> None:
        found = await TrackPreferenceRepository(db_session).list_rated(
            ("yah", "star"), user_id=TEST_USER_ID, sort_by=sort_by, limit=10
        )

        assert found.track_ids == [rated[title] for title in order]
        assert found.total == 3

    async def test_the_song_played_last_comes_first_and_one_never_played_last(
        self, db_session: AsyncSession, rated: dict[str, UUID]
    ) -> None:
        for day, title in enumerate("AC", start=1):
            await db_session.execute(
                update(DBTrack)
                .where(DBTrack.id == rated[title])
                .values(last_played_at=datetime(2025, 1, day, tzinfo=UTC))
            )

        found = await TrackPreferenceRepository(db_session).list_rated(
            ("yah", "star"), user_id=TEST_USER_ID, sort_by="played_at_desc", limit=10
        )

        assert found.track_ids == [rated[title] for title in "CAD"]

    async def test_the_total_counts_what_the_limit_leaves_out(
        self, db_session: AsyncSession, rated: dict[str, UUID]
    ) -> None:
        found = await TrackPreferenceRepository(db_session).list_rated(
            ("yah", "star"), user_id=TEST_USER_ID, sort_by="random", limit=1
        )

        assert len(found.track_ids) == 1
        assert found.total == 3
