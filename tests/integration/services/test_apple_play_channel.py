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

import asyncio
from datetime import UTC, datetime, timedelta
import time
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa

from src.application.runner import execute_use_case
from src.application.services.play_projection_service import PlayProjectionService
from src.application.services.sync_target_runner import (
    run_sync_by_hand,
    run_sync_target,
)
from src.application.use_cases._shared.sync_targets import SyncOptions
from src.application.use_cases.sync_checkpoints import get_sync_checkpoint_statuses
from src.domain.entities import PlayExclusionReason
from src.domain.entities.schedule import Schedule
from src.domain.exceptions import SyncAlreadyRunningError
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from src.infrastructure.connectors.apple.client import (
    AppleMusicAPIClient,
    CatalogSongsLookup,
)
from src.infrastructure.connectors.apple.models import (
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
    AppleMusicSongAttributes,
    AppleMusicSongRelationships,
)
from src.infrastructure.persistence.database.models import (
    DBConnectorPlay,
    DBSyncCheckpoint,
    DBTrackPlay,
)
from src.infrastructure.persistence.database.system_engine import get_system_session
from tests.fixtures import make_connector_play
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


def _catalog_song() -> AppleMusicSong:
    """The song as a lookup by id gives it, with the artist's own id."""
    led_zeppelin = {"id": "994656", "attributes": {"name": "Led Zeppelin"}}
    relationships = AppleMusicSongRelationships.model_validate({
        "artists": {"data": [led_zeppelin]}
    })
    return _song().model_copy(update={"relationships": relationships})


def _page(*songs: AppleMusicSong) -> AppleMusicRecentlyPlayedResponse:
    return AppleMusicRecentlyPlayedResponse(data=list(songs), next=None)


async def _store_older_play(*, exclusion_reason: PlayExclusionReason | None) -> None:
    """A play from two days ago that found no song when it arrived."""
    played_at = datetime.now(UTC) - timedelta(days=2)
    play = make_connector_play(
        service="apple",
        artist_name="Led Zeppelin",
        track_name="Achilles Last Stand",
        service_metadata={"song_id": _SONG_ID},
        played_at=played_at,
        user_id=TEST_USER_ID,
        import_timestamp=played_at,
        import_source="apple_api",
        exclusion_reason=exclusion_reason,
    )

    async def _save(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            await uow.get_connector_play_repository().bulk_insert_connector_plays([
                play
            ])
            await uow.commit()

    await execute_use_case(_save, user_id=TEST_USER_ID)
    async with get_system_session() as session:
        await session.execute(sa.update(DBConnectorPlay).values(updated_at=played_at))
        await session.commit()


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
        StoredToken(
            access_token="fake-mut",
            expires_at=now + 86_400,
            extra_data={"storefront": "us"},
        ),
    )


async def _make_the_poll_due() -> None:
    async with get_system_session() as session:
        await session.execute(sa.update(DBSyncCheckpoint).values(last_polled_at=None))
        await session.commit()


async def _library_state() -> dict[str, int]:
    async with get_system_session() as session:
        row = (
            await session.execute(
                sa.text(
                    "SELECT (SELECT count(*) FROM track_plays) AS plays,"
                    " (SELECT count(*) FROM connector_plays"
                    "  WHERE resolved_track_id IS NULL) AS unresolved,"
                    " (SELECT count(*) FROM resolution_events) AS decisions"
                )
            )
        ).one()
    return dict(row._mapping)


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
            first = await run_sync_by_hand(user_id, "apple:plays", SyncOptions())
            await _make_the_poll_due()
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


class TestOlderPlays:
    # A refused one, and one of an import that was killed before it asked.
    @pytest.mark.parametrize("exclusion_reason", ["unresolved", None])
    async def test_a_play_whose_song_is_known_now_is_counted_once(
        self,
        apple_sign_in: None,
        exclusion_reason: PlayExclusionReason | None,
    ) -> None:
        await _store_older_play(exclusion_reason=exclusion_reason)
        catalog = AsyncMock(
            return_value=CatalogSongsLookup(songs=[_catalog_song()], failed_values=[])
        )
        with (
            patch.object(
                AppleMusicAPIClient,
                "get_recently_played",
                AsyncMock(return_value=_page()),
            ),
            patch.object(AppleMusicAPIClient, "get_songs_by_ids", catalog),
            patch.object(AppleMusicAPIClient, "aclose", AsyncMock()),
        ):
            first = await run_sync_target(
                TEST_USER_ID, "apple:plays", initiated_by="schedule"
            )
            state = await _library_state()
            second = await run_sync_by_hand(TEST_USER_ID, "apple:plays", SyncOptions())

        assert first.result is not None
        assert first.result.to_counts()["older_plays_found"] == 1
        assert state["plays"] == 1
        assert state["unresolved"] == 0
        assert state["decisions"] > 0
        # The poll brought nothing new, so the next one comes later.
        [apple] = await get_sync_checkpoint_statuses(TEST_USER_ID, "apple:plays")
        assert apple.effective_interval_seconds is not None
        assert apple.effective_interval_seconds > 30 * 60

        assert second.result is not None
        assert "older_plays_found" not in second.result.to_counts()
        assert await _library_state() == state
        catalog.assert_awaited_once()

    async def test_a_play_that_finds_no_song_rests_for_a_day(
        self, apple_sign_in: None
    ) -> None:
        """Apple gave no answer, so only the ledger's own clock holds it back."""
        await _store_older_play(exclusion_reason="unresolved")
        catalog = AsyncMock(
            return_value=CatalogSongsLookup(songs=[], failed_values=[_SONG_ID])
        )
        with (
            patch.object(
                AppleMusicAPIClient,
                "get_recently_played",
                AsyncMock(return_value=_page()),
            ),
            patch.object(AppleMusicAPIClient, "get_songs_by_ids", catalog),
            patch.object(AppleMusicAPIClient, "aclose", AsyncMock()),
        ):
            for _ in range(2):
                run = await run_sync_by_hand(TEST_USER_ID, "apple:plays", SyncOptions())
                assert run.status == "completed"

        catalog.assert_awaited_once()
        assert (await _library_state())["unresolved"] == 1

    async def _import_nothing_new(self, **patches: AsyncMock) -> dict:
        """One import by hand of an Apple feed that shows no new song."""
        with (
            patch.multiple(
                AppleMusicAPIClient,
                get_recently_played=AsyncMock(return_value=_page()),
                aclose=AsyncMock(),
                **patches,
            ),
        ):
            run = await run_sync_by_hand(TEST_USER_ID, "apple:plays", SyncOptions())
        assert run.status == "completed"
        assert run.result is not None
        return dict(run.result.to_counts())

    @staticmethod
    async def _a_day_later() -> None:
        async with get_system_session() as session:
            await session.execute(
                sa.update(DBConnectorPlay).values(
                    updated_at=DBConnectorPlay.updated_at - timedelta(days=1)
                )
            )
            await session.commit()

    async def test_a_rebuild_that_failed_is_made_good_the_next_day(
        self, apple_sign_in: None
    ) -> None:
        """The song is stored by then, so only the missing play shows the loss."""
        await _store_older_play(exclusion_reason="unresolved")
        catalog = AsyncMock(
            return_value=CatalogSongsLookup(songs=[_catalog_song()], failed_values=[])
        )
        with patch.object(
            PlayProjectionService,
            "project_observed_days",
            AsyncMock(side_effect=RuntimeError("stopped by a deploy")),
        ):
            counts = await self._import_nothing_new(get_songs_by_ids=catalog)
        assert "older_plays_found" not in counts
        assert (await _library_state())["plays"] == 0
        assert (await _library_state())["unresolved"] == 0

        await self._a_day_later()
        counts = await self._import_nothing_new(get_songs_by_ids=catalog)

        assert counts["older_plays_found"] == 1
        assert (await _library_state())["plays"] == 1
        catalog.assert_awaited_once()

    async def test_a_retry_that_stops_rests_for_a_day_too(
        self, apple_sign_in: None
    ) -> None:
        """Or the same plays would come first at every import."""
        await _store_older_play(exclusion_reason="unresolved")
        broken = AsyncMock(side_effect=RuntimeError("cannot read this one"))

        for _ in range(2):
            await self._import_nothing_new(get_songs_by_ids=broken)

        broken.assert_awaited_once()


class TestTwoSyncsAtOnce:
    async def test_a_sync_by_hand_waits_for_the_poll_that_runs(
        self, apple_sign_in: None
    ) -> None:
        """Both would compare with the same old window and store the play twice."""
        await commit_mapped_track(TEST_USER_ID, "apple", _SONG_ID, duration_ms=625_000)
        answering, answer = asyncio.Event(), asyncio.Event()

        async def _slowly(*_: object, **__: object) -> AppleMusicRecentlyPlayedResponse:
            answering.set()
            await answer.wait()
            return _page(_song())

        with (
            patch.object(AppleMusicAPIClient, "aclose", AsyncMock()),
            patch.object(
                AppleMusicAPIClient,
                "get_recently_played",
                AsyncMock(return_value=_page()),
            ),
        ):
            await run_sync_by_hand(TEST_USER_ID, "apple:plays", SyncOptions())
        await _make_the_poll_due()

        with (
            patch.object(AppleMusicAPIClient, "aclose", AsyncMock()),
            patch.object(AppleMusicAPIClient, "get_recently_played", _slowly),
        ):
            poll = asyncio.create_task(
                run_sync_target(TEST_USER_ID, "apple:plays", initiated_by="schedule")
            )
            async with asyncio.timeout(20):
                await answering.wait()
            with pytest.raises(
                SyncAlreadyRunningError, match="syncing Apple Music plays right now"
            ):
                await run_sync_by_hand(TEST_USER_ID, "apple:plays", SyncOptions())
            answer.set()
            await poll
            # The poll was a moment ago, and the user still gets the sync.
            again = await run_sync_by_hand(TEST_USER_ID, "apple:plays", SyncOptions())

        assert again.status == "completed"
        assert len(await _ledger_rows(TEST_USER_ID)) == 1
