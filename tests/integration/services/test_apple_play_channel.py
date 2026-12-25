"""End-to-end integration of the ``apple:plays`` sync target (v0.11.x).

``run_sync_target("apple:plays", ...)`` must reach the real pipeline: the
registry mints the Apple recently-played importer, the two-phase orchestrator
writes ledger rows on the ``("apple", "apple_api")`` channel, and the
checkpoint (fingerprint + poll time) becomes visible through
``get_sync_checkpoint_statuses``. Only the HTTP edge is faked — the client's
``get_recently_played`` is patched class-level; everything below it is real.

The canonical track is pre-mapped to the Apple catalog id so resolution stays
a database lookup (no storefront/catalog HTTP, no Apple credentials).

Writes go through the process-global engine (``run_sync_target`` and
``run_import`` manage their own sessions and commit), so the test cleans up
its own user's rows instead of relying on savepoint rollback.
"""

from datetime import UTC, datetime
import time
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa

from src.application.runner import execute_use_case
from src.application.services.sync_target_runner import (
    run_sync_by_hand,
    run_sync_target,
)
from src.application.use_cases._shared.sync_targets import SyncOptions
from src.application.use_cases.sync_checkpoints import get_sync_checkpoint_statuses
from src.domain.entities.schedule import Schedule
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from src.infrastructure.connectors.apple.client import AppleMusicAPIClient
from src.infrastructure.connectors.apple.models import (
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
    AppleMusicSongAttributes,
)
from src.infrastructure.persistence.database.models import (
    DBConnectorPlay,
    DBTrackPlay,
)
from src.infrastructure.persistence.database.system_engine import get_system_session
from tests.fixtures.db_seeds import commit_mapped_track
from tests.fixtures.tenants import TEST_USER_ID

pytestmark = pytest.mark.slow

_SONG_ID = "1440857781"


def _song(song_id: str = _SONG_ID) -> AppleMusicSong:
    return AppleMusicSong(
        id=song_id,
        attributes=AppleMusicSongAttributes(
            name="Achilles Last Stand",
            artist_name="Led Zeppelin",
            album_name="Presence",
            duration_in_millis=625_000,
            isrc="GBALB7600123",
        ),
    )


def _page(*songs: AppleMusicSong) -> AppleMusicRecentlyPlayedResponse:
    return AppleMusicRecentlyPlayedResponse(data=list(songs), next=None)


async def _ledger_rows(user_id: str) -> list[DBConnectorPlay]:
    async with get_system_session() as session:
        return list(
            (
                await session.execute(
                    sa.select(DBConnectorPlay).where(DBConnectorPlay.user_id == user_id)
                )
            )
            .scalars()
            .all()
        )


@pytest.fixture
async def apple_sign_in(empty_database) -> None:
    now = int(time.time())
    await get_token_storage().save_token(
        "apple",
        TEST_USER_ID,
        StoredToken(access_token="fake-mut", expires_at=now + 86_400),
    )


class TestApplePlaysSyncTarget:
    async def test_two_polls_land_ledger_rows_and_a_visible_checkpoint(
        self, apple_sign_in: None
    ):
        user_id = TEST_USER_ID
        await commit_mapped_track(user_id, "apple", _SONG_ID, duration_ms=625_000)
        recently_played = AsyncMock(
            side_effect=[
                _page(),  # first poll: empty window, seeds the fingerprint
                _page(_song()),  # second poll: one new play at the head
            ]
        )
        aclose_spy = AsyncMock()
        with (
            patch.object(AppleMusicAPIClient, "get_recently_played", recently_played),
            patch.object(AppleMusicAPIClient, "aclose", aclose_spy),
        ):
            before = datetime.now(UTC)
            # A run by hand asks no policy, so the poll after it is due.
            first = await run_sync_by_hand(user_id, "apple:plays", SyncOptions())
            second = await run_sync_target(user_id, "apple:plays", initiated_by="test")
            after = datetime.now(UTC)

        assert first.status == "completed"
        assert second.status == "completed"
        # No leaked httpx2 pools: each run closes its importer's client,
        # and the second run (which reaches Phase 2) closes the
        # resolver's client too.
        assert aclose_spy.await_count == 3

        rows = await _ledger_rows(user_id)
        assert len(rows) == 1
        row = rows[0]
        assert (row.connector_name, row.import_source) == ("apple", "apple_api")
        assert row.connector_track_identifier == _SONG_ID
        assert row.ms_played is None
        # Midpoint honesty: the stamp sits inside the poll interval.
        assert before <= row.played_at.replace(tzinfo=UTC) <= after
        # Resolution ran through the pre-seeded mapping.
        assert row.resolved_track_id is not None

        # The projection turned the observation into one canonical play.
        async with get_system_session() as session:
            plays = list(
                (
                    await session.execute(
                        sa.select(DBTrackPlay).where(DBTrackPlay.user_id == user_id)
                    )
                )
                .scalars()
                .all()
            )
        assert len(plays) == 1
        assert plays[0].service == "apple"

        [apple] = await get_sync_checkpoint_statuses(user_id, "apple:plays")
        assert apple.has_previous_sync is True

    async def test_a_weekly_schedule_is_polled_and_gets_an_interval(
        self, apple_sign_in: None
    ) -> None:
        """One that the older release stored after the migration ran."""

        async def _store(uow: UnitOfWorkProtocol) -> None:
            async with uow:
                await uow.get_schedule_repository().create(
                    Schedule(
                        user_id=TEST_USER_ID,
                        sync_target="apple:plays",
                        day_of_week=3,
                        next_run_at=datetime.now(UTC),
                    )
                )
                await uow.commit()

        async def _read(uow: UnitOfWorkProtocol) -> Schedule | None:
            async with uow:
                return await uow.get_schedule_repository().get_for_target(
                    user_id=TEST_USER_ID, sync_target="apple:plays"
                )

        await execute_use_case(_store, user_id=TEST_USER_ID)
        with (
            patch.object(
                AppleMusicAPIClient,
                "get_recently_played",
                AsyncMock(return_value=_page(_song())),
            ),
            patch.object(AppleMusicAPIClient, "aclose", AsyncMock()),
        ):
            outcome = await run_sync_target(
                TEST_USER_ID, "apple:plays", initiated_by="schedule"
            )

        assert outcome.status == "completed"
        schedule = await execute_use_case(_read, user_id=TEST_USER_ID)
        assert schedule is not None
        assert schedule.schedule_type == "interval"
        [apple] = await get_sync_checkpoint_statuses(TEST_USER_ID, "apple:plays")
        assert apple.poll_health == "healthy"
        # Two hours at most, whatever the scrobbles say.
        assert apple.effective_interval_seconds is not None
        assert apple.effective_interval_seconds <= 2 * 60 * 60
