"""End-to-end tests for LastFM import workflow.

Tests the complete import pipeline from use case to database:
- Application layer use case orchestration
- Service layer business logic
- Repository layer persistence
- Critical error paths and recovery
"""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, Mock, patch

import pytest
from sqlalchemy import select

from src.application.use_cases.import_play_history import (
    ImportTracksCommand,
    ImportTracksUseCase,
)
from src.domain.repositories.play import PlayImportRequest
from src.infrastructure.connectors._shared.inward_track_resolver import (
    TrackResolutionMetrics,
)
from src.infrastructure.connectors.lastfm.play_resolver import (
    LastfmConnectorPlayResolver,
)
from src.infrastructure.connectors.lastfm.scrobbles import Scrobble
from src.infrastructure.persistence.database.models import DBTrackPlay
from tests.fixtures import TEST_USER_ID
from tests.fixtures.connector_transport import FakeTokenStorage


@pytest.fixture(autouse=True)
def _connected_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """The user has connected their Last.fm account."""
    monkeypatch.setattr(
        "src.infrastructure.connectors.lastfm.play_importer.get_token_storage",
        lambda: FakeTokenStorage(token={"account_name": "ash"}),
    )


@pytest.mark.slow
class TestLastfmImportE2E:
    """End-to-end tests for complete LastFM import workflow."""

    @pytest.fixture
    def unit_of_work(self, db_session):
        """Real UnitOfWork for E2E testing using isolated test database."""
        from src.infrastructure.persistence.repositories.factories import (
            get_unit_of_work,
        )

        return get_unit_of_work(db_session)

    # E2E TEST 1: Complete Incremental Import Success Path
    async def test_complete_incremental_import_success(
        self, unit_of_work, db_session, test_data_tracker
    ):
        """The one scrobble in the window lands as a track play on its track."""

        # Create test track in database before starting the test
        from src.domain.entities import ArtistCredit, Track

        track = Track(
            title="Test Song",
            artists=[ArtistCredit(credited_name="Test Artist")],
            album="Test Album",
            user_id=TEST_USER_ID,
        )
        track_repo = unit_of_work.get_track_repository()
        test_track = await track_repo.save_track(track)
        await unit_of_work.commit()

        with patch(
            "src.infrastructure.connectors.lastfm.play_importer.LastFMConnector"
        ) as mock_connector_class:
            # Mock connector setup
            mock_connector = Mock(aclose=AsyncMock())
            mock_connector_class.return_value = mock_connector

            # Make the connector method async - return different records for different time periods
            async def mock_get_recent_tracks(*args, **kwargs):
                from_time = kwargs.get("from_time")
                if from_time and from_time.day == 1:  # First day
                    return [
                        Scrobble(
                            track_name="Test Song",
                            artist_name="Test Artist",
                            album_name="Test Album",
                            played_at=datetime(2024, 1, 1, 12, 0, tzinfo=UTC),
                            service_metadata={"test": "metadata"},
                        )
                    ]
                # Other days - return empty to avoid confusion
                return []

            mock_connector.get_recent_tracks = mock_get_recent_tracks

            # Mock resolution to return the pre-created track in input order.
            with patch.object(
                LastfmConnectorPlayResolver,
                "_resolve_plays_to_canonical_tracks",
                return_value=([test_track], TrackResolutionMetrics(created=1)),
            ):
                # Arrange - Create command for incremental import
                command = ImportTracksCommand(
                    service="lastfm",
                    user_id=TEST_USER_ID,
                    request=PlayImportRequest(
                        since=datetime(2024, 1, 1, tzinfo=UTC),
                        until=datetime(2024, 1, 2, tzinfo=UTC),
                    ),
                )

                # Act - Execute complete import
                use_case = ImportTracksUseCase()
                result = await use_case.execute(command, unit_of_work)

                # Assert - the scrobble reached the ledger as one track play
                assert result.summary_metrics.get("errors") == 0
                played = (
                    (
                        await db_session.execute(
                            select(DBTrackPlay.played_at).where(
                                DBTrackPlay.track_id == test_track.id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert played == [datetime(2024, 1, 1, 12, 0, tzinfo=UTC)]

    # E2E TEST 2: Error Recovery - API Failure
    async def test_api_failure_error_handling(self, unit_of_work, test_data_tracker):
        """Test E2E error handling when LastFM API fails."""

        with patch(
            "src.infrastructure.connectors.lastfm.play_importer.LastFMConnector"
        ) as mock_connector_class:
            # Mock connector that fails
            mock_connector = Mock(aclose=AsyncMock())

            # Make the connector method async that raises exception
            async def mock_get_recent_tracks_error(*args, **kwargs):
                raise Exception("API Error")

            mock_connector.get_recent_tracks = mock_get_recent_tracks_error
            mock_connector_class.return_value = mock_connector

            # Arrange
            command = ImportTracksCommand(
                service="lastfm",
                user_id=TEST_USER_ID,
                request=PlayImportRequest(
                    since=datetime(2024, 1, 1, tzinfo=UTC),
                    until=datetime(2024, 1, 2, tzinfo=UTC),
                ),
            )

            # Act
            use_case = ImportTracksUseCase()
            result = await use_case.execute(command, unit_of_work)

            # Assert - Should return error result, not raise exception
            assert result.summary_metrics.get("errors") > 0
            assert result.summary_metrics.get("track_plays") == 0

            # Note: failed_batches might be 0 since error occurs during setup, not batch processing
            # Error details are in metadata
            assert "errors" in str(result.metadata)

    # E2E TEST 3: Boundary Condition - Empty Data
    async def test_empty_data_handling(self, unit_of_work, test_data_tracker):
        """Test E2E handling when no data is available to import."""

        with patch(
            "src.infrastructure.connectors.lastfm.play_importer.LastFMConnector"
        ) as mock_connector_class:
            # Mock connector returning empty data
            mock_connector = Mock(aclose=AsyncMock())

            # Make the connector method async
            async def mock_get_recent_tracks_empty(*args, **kwargs):
                return []

            mock_connector.get_recent_tracks = mock_get_recent_tracks_empty
            mock_connector_class.return_value = mock_connector

            # Arrange
            command = ImportTracksCommand(
                service="lastfm",
                user_id=TEST_USER_ID,
                request=PlayImportRequest(
                    since=datetime(2024, 1, 1, tzinfo=UTC),
                    until=datetime(2024, 1, 2, tzinfo=UTC),
                ),
            )

            # Act
            use_case = ImportTracksUseCase()
            result = await use_case.execute(command, unit_of_work)

            # Assert - Should handle empty data gracefully
            assert result.summary_metrics.get("errors") == 0
            assert result.summary_metrics.get("track_plays") == 0
            assert result.summary_metrics.get("raw_plays") == 0

    # E2E TEST 4: Critical Path - Checkpoint Persistence
    async def test_checkpoint_persistence_e2e(self, unit_of_work, test_data_tracker):
        """The first run persists its cursor; a dateless run resumes from it."""

        # Create test track in database before starting the test
        from src.domain.entities import ArtistCredit, Track

        track = Track(
            title="Checkpoint Test",
            artists=[ArtistCredit(credited_name="Test Artist")],
            user_id=TEST_USER_ID,
        )
        track_repo = unit_of_work.get_track_repository()
        test_track = await track_repo.save_track(track)
        await unit_of_work.commit()

        with patch(
            "src.infrastructure.connectors.lastfm.play_importer.LastFMConnector"
        ) as mock_connector_class:
            mock_connector = Mock(aclose=AsyncMock())

            # Make the connector method async - track calls to differentiate between imports
            call_count = 0
            requested_from: list[datetime] = []

            async def mock_get_recent_tracks_checkpoint(*args, **kwargs):
                nonlocal call_count
                call_count += 1
                requested_from.append(kwargs["from_time"])
                # First call (explicit dates) returns data, second call (checkpoint) returns empty
                if call_count == 1:
                    return [
                        Scrobble(
                            track_name="Checkpoint Test",
                            artist_name="Test Artist",
                            played_at=datetime(2024, 2, 15, 15, 30, tzinfo=UTC),
                            service_metadata={},
                        )
                    ]
                # Second call should find no new data (checkpoint is recent)
                return []

            mock_connector.get_recent_tracks = mock_get_recent_tracks_checkpoint
            mock_connector_class.return_value = mock_connector

            # First import resolves one play; the checkpoint re-run finds no
            # new plays, so the resolver short-circuits before this seam.
            with patch.object(
                LastfmConnectorPlayResolver,
                "_resolve_plays_to_canonical_tracks",
                return_value=([test_track], TrackResolutionMetrics(created=1)),
            ):
                # Act - Run import with specific date range
                command = ImportTracksCommand(
                    service="lastfm",
                    user_id=TEST_USER_ID,
                    request=PlayImportRequest(
                        since=datetime(2024, 2, 15, tzinfo=UTC),
                        until=datetime(2024, 2, 16, tzinfo=UTC),
                    ),
                )

                use_case = ImportTracksUseCase()
                result = await use_case.execute(command, unit_of_work)

                # Assert - Import succeeded and committed its window's cursor:
                # the window's last day, tagged with the Last.fm account.
                assert result.summary_metrics.get("errors") == 0
                checkpoint = (
                    await unit_of_work.get_checkpoint_repository().get_sync_checkpoint(
                        TEST_USER_ID, "lastfm", "plays"
                    )
                )
                assert checkpoint is not None
                assert checkpoint.cursor == "2024-02-16@ash"

                # A dateless incremental run resumes from that cursor
                first_run_calls = len(requested_from)
                incremental_command = ImportTracksCommand(
                    service="lastfm",
                    user_id=TEST_USER_ID,
                    # No dates - should use checkpoint
                )

                incremental_result = await use_case.execute(
                    incremental_command, unit_of_work
                )
                assert incremental_result.summary_metrics.get("errors") == 0
                # The cursor day is re-fetched first (late scrobbles), not the
                # 30-day default window.
                assert requested_from[first_run_calls].date() == date(2024, 2, 16)
