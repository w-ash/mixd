"""End-to-end integration of the ``apple:plays`` sync target (v0.11.x).

``run_sync_target("apple:plays", ...)`` must reach the real pipeline: the
registry mints the Apple recently-played importer, the two-phase orchestrator
writes ledger rows on the ``("apple", "apple_api")`` channel, and the
checkpoint (fingerprint + poll time) becomes visible through
``get_all_checkpoint_statuses``. Only the HTTP edge is faked — the client's
``get_recently_played`` is patched class-level; everything below it is real.

The canonical track is pre-mapped to the Apple catalog id so resolution stays
a database lookup (no storefront/catalog HTTP, no Apple credentials).

Writes go through the process-global engine (``run_sync_target`` and
``run_import`` manage their own sessions and commit), so the test cleans up
its own user's rows instead of relying on savepoint rollback.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa

from src.application.services.sync_target_runner import run_sync_target
from src.application.use_cases.sync_likes import get_all_checkpoint_statuses
from src.infrastructure.connectors.apple_music.client import AppleMusicAPIClient
from src.infrastructure.connectors.apple_music.models import (
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
    AppleMusicSongAttributes,
)
from src.infrastructure.persistence.database.models import (
    DBConnectorPlay,
    DBTrackPlay,
)
from src.infrastructure.persistence.database.system_engine import get_system_session
from tests.fixtures.db_seeds import commit_mapped_track, delete_user_rows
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


class TestApplePlaysSyncTarget:
    async def test_two_polls_land_ledger_rows_and_a_visible_checkpoint(
        self, app_database
    ):
        user_id = TEST_USER_ID
        await commit_mapped_track(user_id, "apple", _SONG_ID, duration_ms=625_000)
        try:
            recently_played = AsyncMock(
                side_effect=[
                    _page(),  # first poll: empty window, seeds the fingerprint
                    _page(_song()),  # second poll: one new play at the head
                ]
            )
            aclose_spy = AsyncMock()
            with (
                patch.object(
                    AppleMusicAPIClient, "get_recently_played", recently_played
                ),
                patch.object(AppleMusicAPIClient, "aclose", aclose_spy),
            ):
                before = datetime.now(UTC)
                first = await run_sync_target(
                    user_id, "apple:plays", initiated_by="test"
                )
                second = await run_sync_target(
                    user_id, "apple:plays", initiated_by="test"
                )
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

            statuses = await get_all_checkpoint_statuses(user_id)
            apple = next(
                s for s in statuses if (s.service, s.entity_type) == ("apple", "plays")
            )
            assert apple.has_previous_sync is True
        finally:
            await delete_user_rows(user_id)
