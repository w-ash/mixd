"""Unit tests for MatchAndIdentifyTracksUseCase.

Tests the identity resolution pipeline: existing mapping lookup, raw match
fetching, domain evaluation, mapping persistence, and review candidate persistence.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid7

import pytest

from src.application.use_cases.match_and_identify_tracks import (
    MatchAndIdentifyTracksCommand,
    MatchAndIdentifyTracksUseCase,
)
from src.domain.entities.progress import OperationStatus
from src.domain.entities.track import TrackList
from src.domain.matching.types import (
    ConfidenceEvidence,
    EvaluationResult,
    MatchFailure,
    MatchFailureReason,
    MatchResult,
    ProviderMatchResult,
)
from tests.fixtures import make_track
from tests.fixtures.mocks import make_mock_uow


class _SteppingClock:
    """Stand-in for the timer's ``datetime``: each ``now()`` is 250 ms later."""

    def __init__(self) -> None:
        self._now = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self, tz=None):
        current = self._now
        self._now += timedelta(milliseconds=250)
        return current


@pytest.fixture
def mock_connector():
    """Mock connector instance for identity resolution."""
    return AsyncMock()


@pytest.fixture
def mock_uow():
    """Mock UnitOfWork with track identity service."""
    uow = make_mock_uow()

    identity_service = AsyncMock()
    identity_service.get_existing_identity_mappings.return_value = {}
    identity_service.get_raw_external_matches.return_value = ProviderMatchResult()
    identity_service.persist_identity_mappings.side_effect = lambda matches, _: matches
    uow.get_track_identity_service = MagicMock(return_value=identity_service)

    return uow


class TestMatchAndIdentifyTracksCommand:
    """Test command construction and validation."""

    def test_empty_connector_name_rejected(self, mock_connector):
        """Test that empty connector name is rejected."""
        tracklist = TrackList(tracks=[make_track()])
        with pytest.raises(ValueError, match="Connector name must be specified"):
            MatchAndIdentifyTracksCommand(
                user_id="test-user",
                tracklist=tracklist,
                connector="",
                connector_instance=mock_connector,
            )

    def test_none_connector_instance_rejected(self):
        """Test that None connector instance is rejected."""
        tracklist = TrackList(tracks=[make_track()])
        with pytest.raises(ValueError, match="Connector instance must be provided"):
            MatchAndIdentifyTracksCommand(
                user_id="test-user",
                tracklist=tracklist,
                connector="spotify",
                connector_instance=None,
            )


class TestMatchAndIdentifyTracksUseCase:
    """Test use case execution paths."""

    async def test_empty_tracklist_returns_early(self, mock_uow, mock_connector):
        """Test that empty tracklist returns immediately with zero counts."""
        tracklist = TrackList(tracks=[])
        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        result = await use_case.execute(command, mock_uow)

        assert result.track_count == 0
        assert result.resolved_count == 0
        assert result.identity_mappings == {}
        assert not result.errors

    async def test_all_tracks_already_have_mappings(self, mock_uow, mock_connector):
        """Test that existing mappings are returned without re-resolution."""
        tracks = [make_track(), make_track()]
        tracklist = TrackList(tracks=tracks)

        # All tracks already have mappings
        identity_service = mock_uow.get_track_identity_service()
        existing = {
            tracks[0].id: MagicMock(),  # Already resolved
            tracks[1].id: MagicMock(),
        }
        identity_service.get_existing_identity_mappings.return_value = existing

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        result = await use_case.execute(command, mock_uow)

        assert result.track_count == 2
        assert result.resolved_count == 2
        assert result.identity_mappings == existing
        assert not result.errors
        # Should NOT have called get_raw_external_matches (no tracks need resolution)
        identity_service.get_raw_external_matches.assert_not_called()

    async def test_new_tracks_resolved_and_persisted(self, mock_uow, mock_connector):
        """Test full resolution pipeline for unresolved tracks."""
        tracks = [make_track(), make_track()]
        tracklist = TrackList(tracks=tracks)

        identity_service = mock_uow.get_track_identity_service()
        # Track 0 already mapped, track 1 needs resolution
        identity_service.get_existing_identity_mappings.return_value = {
            tracks[0].id: MagicMock(),
        }

        # Raw matches from infrastructure
        raw_matches = {
            tracks[1].id: {
                "connector_id": "spotify_2",
                "match_method": "artist_title",
                "service_data": {"title": "Song", "artist": "Artist"},
            }
        }
        identity_service.get_raw_external_matches.return_value = ProviderMatchResult(
            raw_matches
        )

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        # The evaluation service is internal to the use case; we need to
        # patch it at class level due to slots=True

        new_match = MagicMock()
        evaluation = EvaluationResult(
            accepted={tracks[1].id: new_match},
            review_candidates={},
        )
        with patch.object(
            MatchAndIdentifyTracksUseCase,
            "_evaluation_service",
            create=True,
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, mock_uow)

        assert result.resolved_count == 2  # 1 existing + 1 new
        assert not result.errors
        # Only the unmapped track goes to the provider.
        assert identity_service.get_raw_external_matches.await_args.args[0] == [
            tracks[1]
        ]
        # Only the newly accepted match is persisted; the existing one is not rewritten.
        identity_service.persist_identity_mappings.assert_awaited_once_with(
            {tracks[1].id: new_match}, "spotify"
        )
        assert result.identity_mappings[tracks[1].id] is new_match

    async def test_resolution_error_captured_in_result(self, mock_uow, mock_connector):
        """Test that exceptions during resolution are captured, not propagated."""
        tracks = [make_track()]
        tracklist = TrackList(tracks=tracks)

        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_existing_identity_mappings.return_value = {}
        identity_service.get_raw_external_matches.side_effect = RuntimeError(
            "API timeout"
        )

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        result = await use_case.execute(command, mock_uow)

        assert result.resolved_count == 0
        assert len(result.errors) == 1
        assert "API timeout" in result.errors[0]

    async def test_result_reports_the_measured_time(
        self, mock_uow, mock_connector, monkeypatch
    ):
        """The run's duration reaches the result, measured by the timer's clock."""
        monkeypatch.setattr(
            "src.application.utilities.timing.datetime", _SteppingClock()
        )
        tracklist = TrackList(tracks=[])
        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        result = await use_case.execute(command, mock_uow)

        assert result.execution_time_ms == 250


def _song(title: str):
    return make_track(title=title, artist="Radiohead", duration_ms=239_000)


def _answer(title: str, **stated) -> dict[str, object]:
    return {
        "connector_id": f"id-{title}",
        "match_method": "isrc",
        "service_data": {"title": title, "artist": "Radiohead", **stated},
    }


class TestWhatIsRemembered:
    """A song that still has no id waits, unless nobody answered for it."""

    async def test_only_an_answer_puts_a_song_on_the_clock(
        self, mock_uow, mock_connector
    ):
        found, refused, to_review, missing, failed, withheld, garbled = songs = [
            _song(title)
            for title in (
                "Creep",
                "Lucky",
                "Airbag",
                "Bones",
                "Just",
                "Nude",
                "Reckoner",
            )
        ]
        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_raw_external_matches.return_value = ProviderMatchResult(
            matches={
                found.id: _answer("Creep", duration_ms=239_000),
                refused.id: {
                    "connector_id": "other",
                    "match_method": "artist_title",
                    "service_data": {"title": "Yesterday", "artist": "The Beatles"},
                },
                # Without a length, the ISRC alone doesn't settle it.
                to_review.id: _answer("Airbag"),
                withheld.id: _answer("Nude", duration_ms=239_000),
            },
            failures=[
                MatchFailure(
                    missing.id, MatchFailureReason.NO_RESULTS, "spotify", "isrc"
                ),
                MatchFailure(
                    failed.id,
                    MatchFailureReason.API_ERROR,
                    "spotify",
                    "isrc",
                    "HTTP 503",
                ),
                # Found by its names, after the request with its ISRC failed.
                MatchFailure(
                    found.id, MatchFailureReason.API_ERROR, "spotify", "isrc", "503"
                ),
                MatchFailure(
                    garbled.id,
                    MatchFailureReason.INVALID_RESPONSE,
                    "spotify",
                    "isrc",
                    "No id",
                ),
            ],
        )
        # The user unlinked this pair before, so it isn't stored.
        identity_service.persist_identity_mappings.side_effect = lambda matches, _: {
            track_id: match
            for track_id, match in matches.items()
            if track_id != withheld.id
        }

        result = await MatchAndIdentifyTracksUseCase().execute(
            MatchAndIdentifyTracksCommand(
                user_id="test-user",
                tracklist=TrackList(tracks=songs),
                connector="spotify",
                connector_instance=mock_connector,
            ),
            mock_uow,
        )

        assert result.errors == []
        assert set(result.identity_mappings) == {found.id}
        assert result.unanswered == {failed.id: "HTTP 503", garbled.id: "No id"}
        recorder = mock_uow.get_resolution_recorder()
        whose = {"user_id": "test-user", "connector_name": "spotify"}
        recorder.remember_not_on_service.assert_awaited_once_with(
            [refused, to_review, missing, withheld], **whose
        )
        recorder.forget_not_on_service.assert_awaited_once_with([found.id], **whose)
        no_match = [
            decision.track_id
            for call in recorder.record.await_args_list
            for decision in call.args[0]
            if decision.event_type == "no_match"
        ]
        assert no_match == [missing.id]

    async def test_a_song_that_nobody_can_ask_about_is_no_miss(
        self, mock_uow, mock_connector
    ):
        song = _song("Creep")
        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_raw_external_matches.return_value = ProviderMatchResult(
            failures=[
                MatchFailure(song.id, MatchFailureReason.NO_ISRC, "apple", "isrc")
            ]
        )

        result = await MatchAndIdentifyTracksUseCase().execute(
            MatchAndIdentifyTracksCommand(
                user_id="test-user",
                tracklist=TrackList(tracks=[song]),
                connector="apple",
                connector_instance=mock_connector,
            ),
            mock_uow,
        )

        assert result.unanswered == {}
        recorder = mock_uow.get_resolution_recorder()
        assert recorder.remember_not_on_service.await_args.args == ([],)
        assert [call.args for call in recorder.record.await_args_list] == []

    async def test_a_song_that_waits_says_until_when(self, mock_uow, mock_connector):
        song, due = _song("Creep"), datetime(2026, 1, 9, tzinfo=UTC)
        recorder = mock_uow.get_resolution_recorder()
        recorder.not_to_ask_for.return_value = {song.id: due}

        result = await MatchAndIdentifyTracksUseCase().execute(
            MatchAndIdentifyTracksCommand(
                user_id="test-user",
                tracklist=TrackList(tracks=[song]),
                connector="spotify",
                connector_instance=mock_connector,
            ),
            mock_uow,
        )

        assert result.waiting == {song.id: due}
        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_raw_external_matches.assert_not_awaited()

    async def test_an_error_of_the_whole_run_answers_for_no_song(
        self, mock_uow, mock_connector
    ):
        song = _song("Creep")
        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_raw_external_matches.side_effect = RuntimeError("down")

        result = await MatchAndIdentifyTracksUseCase().execute(
            MatchAndIdentifyTracksCommand(
                user_id="test-user",
                tracklist=TrackList(tracks=[song]),
                connector="spotify",
                connector_instance=mock_connector,
            ),
            mock_uow,
        )

        assert set(result.unanswered) == {song.id}
        recorder = mock_uow.get_resolution_recorder()
        recorder.remember_not_on_service.assert_not_awaited()


class TestMatchAndIdentifyTracksProgress:
    """Test progress reporting integration in the use case."""

    async def test_creates_sub_operation_when_progress_broker_provided(
        self, mock_uow, mock_connector
    ):
        """Use case creates a matching sub-operation and completes it on success."""
        tracks = [make_track(), make_track()]
        tracklist = TrackList(tracks=tracks)

        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_existing_identity_mappings.return_value = {}
        identity_service.get_raw_external_matches.return_value = ProviderMatchResult()

        mock_progress = AsyncMock()
        mock_progress.start_operation = AsyncMock(return_value="sub-op-1")
        mock_progress.emit_progress = AsyncMock()
        mock_progress.complete_operation = AsyncMock()

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
            progress_broker=mock_progress,
            parent_operation_id="parent-op-1",
        )

        evaluation = EvaluationResult(accepted={}, review_candidates={})

        use_case = MatchAndIdentifyTracksUseCase()
        with patch.object(
            MatchAndIdentifyTracksUseCase,
            "_evaluation_service",
            create=True,
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, mock_uow)

        assert not result.errors

        # Verify sub-operation was started
        mock_progress.start_operation.assert_called_once()
        start_op_args = mock_progress.start_operation.call_args.args[0]
        assert start_op_args.description == "Matching tracks to spotify"
        assert start_op_args.total_items == 2

        # Verify sub-operation was completed successfully
        mock_progress.complete_operation.assert_awaited_once_with(
            "sub-op-1", OperationStatus.COMPLETED
        )

        # Verify progress_callback was passed to get_raw_external_matches
        call_kwargs = identity_service.get_raw_external_matches.call_args.kwargs
        assert call_kwargs["progress_callback"] is not None

    async def test_no_sub_operation_without_progress_broker(
        self, mock_uow, mock_connector
    ):
        """Use case does not create sub-operations when progress_broker is None."""
        tracks = [make_track()]
        tracklist = TrackList(tracks=tracks)

        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_existing_identity_mappings.return_value = {}
        identity_service.get_raw_external_matches.return_value = ProviderMatchResult()

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
            # No progress_broker or parent_operation_id
        )

        evaluation = EvaluationResult(accepted={}, review_candidates={})

        use_case = MatchAndIdentifyTracksUseCase()
        with patch.object(
            MatchAndIdentifyTracksUseCase,
            "_evaluation_service",
            create=True,
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, mock_uow)

        assert not result.errors

        # Verify progress_callback was None (no progress_broker provided)
        call_kwargs = identity_service.get_raw_external_matches.call_args.kwargs
        assert call_kwargs["progress_callback"] is None

    async def test_sub_operation_completed_as_failed_on_error(
        self, mock_uow, mock_connector
    ):
        """Sub-operation is marked as failed when matching raises an exception."""
        tracks = [make_track()]
        tracklist = TrackList(tracks=tracks)

        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_existing_identity_mappings.return_value = {}
        identity_service.get_raw_external_matches.side_effect = RuntimeError(
            "API error"
        )

        mock_progress = AsyncMock()
        mock_progress.start_operation = AsyncMock(return_value="sub-op-fail")
        mock_progress.emit_progress = AsyncMock()
        mock_progress.complete_operation = AsyncMock()

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="lastfm",
            connector_instance=mock_connector,
            progress_broker=mock_progress,
            parent_operation_id="parent-op-2",
        )

        use_case = MatchAndIdentifyTracksUseCase()
        result = await use_case.execute(command, mock_uow)

        # Error should be captured in result
        assert len(result.errors) == 1
        assert "API error" in result.errors[0]

        # Sub-operation was started
        mock_progress.start_operation.assert_called_once()

        # Sub-operation was completed as FAILED
        mock_progress.complete_operation.assert_called_once()
        complete_args = mock_progress.complete_operation.call_args.args
        assert complete_args[0] == "sub-op-fail"
        assert complete_args[1] == OperationStatus.FAILED

    async def test_no_sub_operation_when_all_tracks_already_mapped(
        self, mock_uow, mock_connector
    ):
        """No sub-operation is created when all tracks already have mappings."""
        tracks = [make_track()]
        tracklist = TrackList(tracks=tracks)

        identity_service = mock_uow.get_track_identity_service()
        identity_service.get_existing_identity_mappings.return_value = {
            tracks[0].id: MagicMock(),
        }

        mock_progress = AsyncMock()
        mock_progress.start_operation = AsyncMock(return_value="sub-op-unused")

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=tracklist,
            connector="spotify",
            connector_instance=mock_connector,
            progress_broker=mock_progress,
            parent_operation_id="parent-op-3",
        )

        use_case = MatchAndIdentifyTracksUseCase()
        result = await use_case.execute(command, mock_uow)

        assert result.resolved_count == 1
        assert not result.errors

        # No sub-operation created because all tracks were already mapped
        mock_progress.start_operation.assert_not_called()
        identity_service.get_raw_external_matches.assert_not_called()


@pytest.fixture
def review_setup(mock_connector):
    """Set up tracks and review candidates for review persistence tests."""
    tracks = [make_track(), make_track()]
    tracklist = TrackList(tracks=tracks)

    # Build review candidates with realistic service_data
    ct_id_0 = uuid7()
    ct_id_1 = uuid7()

    review_candidates = {
        tracks[0].id: MatchResult(
            track=tracks[0],
            success=False,
            review_required=True,
            connector_id="sp_track_abc",
            confidence=65,
            match_method="artist_title",
            service_data={
                "title": "Close Match",
                "artists": ["Artist A"],
                "album": "Album X",
                "duration_ms": 240000,
                "isrc": "USRC12345678",
            },
            evidence=ConfidenceEvidence(
                base_score=60,
                title_similarity=0.85,
                artist_similarity=0.90,
                match_weight=3.5,
                final_score=65,
            ),
        ),
        tracks[1].id: MatchResult(
            track=tracks[1],
            success=False,
            review_required=True,
            connector_id="sp_track_def",
            confidence=55,
            match_method="artist_title",
            service_data={
                "title": "Maybe Match",
                "artists": ["Artist B"],
            },
        ),
    }

    # Map connector IDs to database UUIDs
    ct_id_map = {
        ("spotify", "sp_track_abc"): ct_id_0,
        ("spotify", "sp_track_def"): ct_id_1,
    }

    return {
        "tracks": tracks,
        "tracklist": tracklist,
        "review_candidates": review_candidates,
        "ct_id_map": ct_id_map,
        "ct_ids": (ct_id_0, ct_id_1),
    }


class TestPersistReviewCandidates:
    """Test review candidate persistence through the use case execute path."""

    async def test_review_candidates_persisted(
        self, mock_uow, mock_connector, review_setup
    ):
        """Review candidates create connector_tracks then MatchReview records."""
        uow = mock_uow
        identity_service = uow.get_track_identity_service()
        identity_service.get_existing_identity_mappings.return_value = {}
        identity_service.get_raw_external_matches.return_value = ProviderMatchResult()

        connector_repo = uow.get_connector_repository()
        connector_repo.ensure_connector_tracks.return_value = review_setup["ct_id_map"]

        review_repo = uow.get_match_review_repository()

        evaluation = EvaluationResult(
            accepted={},
            review_candidates=review_setup["review_candidates"],
        )

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=review_setup["tracklist"],
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        with patch.object(
            MatchAndIdentifyTracksUseCase,
            "_evaluation_service",
            create=True,
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, uow)

        assert not result.errors

        # Phase 1: ensure_connector_tracks was called with correct data
        connector_repo.ensure_connector_tracks.assert_called_once()
        call_args = connector_repo.ensure_connector_tracks.call_args
        assert call_args[0][0] == "spotify"
        tracks_data = call_args[0][1]
        assert len(tracks_data) == 2
        assert tracks_data[0]["connector_id"] == "sp_track_abc"
        assert tracks_data[0]["title"] == "Close Match"
        assert tracks_data[0]["artists"] == ["Artist A"]

        # Phase 2: create_reviews_batch was called with MatchReview entities
        review_repo.create_reviews_batch.assert_called_once()
        reviews = review_repo.create_reviews_batch.call_args[0][0]
        assert len(reviews) == 2

        # Verify first review has correct fields
        r0 = next(
            r for r in reviews if r.connector_track_id == review_setup["ct_ids"][0]
        )
        assert r0.connector_name == "spotify"
        assert r0.match_method == "artist_title"
        assert r0.confidence == 65
        assert r0.match_weight == 3.5

    async def test_review_candidates_without_evidence_default_weight(
        self, mock_uow, mock_connector, review_setup
    ):
        """MatchReview.match_weight defaults to 0.0 when evidence is None."""
        uow = mock_uow
        identity_service = uow.get_track_identity_service()
        identity_service.get_existing_identity_mappings.return_value = {}
        identity_service.get_raw_external_matches.return_value = ProviderMatchResult()

        # Use only the second candidate (no evidence)
        track = review_setup["tracks"][1]
        no_evidence_candidate = review_setup["review_candidates"][track.id]
        candidates = {track.id: no_evidence_candidate}

        ct_id = uuid7()
        connector_repo = uow.get_connector_repository()
        connector_repo.ensure_connector_tracks.return_value = {
            ("spotify", "sp_track_def"): ct_id,
        }

        review_repo = uow.get_match_review_repository()

        evaluation = EvaluationResult(accepted={}, review_candidates=candidates)

        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=TrackList(tracks=[track]),
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        with patch.object(
            MatchAndIdentifyTracksUseCase,
            "_evaluation_service",
            create=True,
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            await use_case.execute(command, uow)

        reviews = review_repo.create_reviews_batch.call_args[0][0]
        assert len(reviews) == 1
        assert reviews[0].match_weight == 0.0
        assert reviews[0].confidence_evidence is None


class TestReviewQueueConsultsTheCannotLinkStore:
    """A verdict already given must not come back as a question.

    The accept path has consulted the store since v0.10.2; the queue did not,
    so the one pair a human had actually looked at and refused was the one that
    kept reappearing — and re-queueing it also spends the scarcest thing mixd
    has, which is the user's attention.
    """

    async def test_a_rejected_pair_is_not_re_queued(
        self, mock_uow, mock_connector, review_setup
    ):
        uow = mock_uow
        connector_repo = uow.get_connector_repository()
        connector_repo.ensure_connector_tracks.return_value = review_setup["ct_id_map"]
        review_repo = uow.get_match_review_repository()

        recorder = uow.get_resolution_recorder()
        rejected_track = review_setup["tracks"][0]
        recorder.active_rejections.return_value = frozenset({
            ("sp_track_abc", rejected_track.id)
        })

        evaluation = EvaluationResult(
            accepted={}, review_candidates=review_setup["review_candidates"]
        )
        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=review_setup["tracklist"],
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        with patch.object(
            MatchAndIdentifyTracksUseCase, "_evaluation_service", create=True
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, uow)

        assert not result.errors
        reviews = review_repo.create_reviews_batch.call_args[0][0]
        assert [r.track_id for r in reviews] == [review_setup["tracks"][1].id]
        # …and no `queued` event is written for the pair that was dropped.
        queued = [
            decision
            for call in recorder.record.await_args_list
            for decision in call.args[0]
            if decision.event_type == "queued"
        ]
        assert [decision.track_id for decision in queued] == [
            review_setup["tracks"][1].id
        ]

    async def test_nothing_is_queued_when_every_candidate_is_rejected(
        self, mock_uow, mock_connector, review_setup
    ):
        uow = mock_uow
        review_repo = uow.get_match_review_repository()
        recorder = uow.get_resolution_recorder()
        recorder.active_rejections.return_value = frozenset({
            ("sp_track_abc", review_setup["tracks"][0].id),
            ("sp_track_def", review_setup["tracks"][1].id),
        })

        evaluation = EvaluationResult(
            accepted={}, review_candidates=review_setup["review_candidates"]
        )
        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=review_setup["tracklist"],
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        with patch.object(
            MatchAndIdentifyTracksUseCase, "_evaluation_service", create=True
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, uow)

        assert not result.errors
        review_repo.create_reviews_batch.assert_not_called()
        uow.get_connector_repository().ensure_connector_tracks.assert_not_called()


class TestQueuedEventsMatchWhatWasActuallyAsked:
    """`queued` is calibration's queue-admission stratum, recorded at p=1.0.

    A candidate whose review the user has already answered is skipped by the
    pending guard and never written. Logging it as offered puts a question
    nobody was asked into the one stratum that has to be a faithful record of
    the questions that were — and at the probability calibration trusts most.
    """

    async def test_a_candidate_the_pending_guard_skipped_is_not_logged(
        self, mock_uow, mock_connector, review_setup
    ):
        uow = mock_uow
        connector_repo = uow.get_connector_repository()
        connector_repo.ensure_connector_tracks.return_value = review_setup["ct_id_map"]
        recorder = uow.get_resolution_recorder()

        # The second candidate already has a resolved review, so the guard
        # refuses to reopen it and it is absent from the rows written.
        offered = review_setup["tracks"][0].id
        review_repo = uow.get_match_review_repository()
        review_repo.create_reviews_batch.side_effect = lambda reviews: [
            review for review in reviews if review.track_id == offered
        ]

        evaluation = EvaluationResult(
            accepted={}, review_candidates=review_setup["review_candidates"]
        )
        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=review_setup["tracklist"],
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        with patch.object(
            MatchAndIdentifyTracksUseCase, "_evaluation_service", create=True
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, uow)

        assert not result.errors
        submitted = review_repo.create_reviews_batch.call_args[0][0]
        assert len(submitted) == 2, "both candidates are still offered to the repo"
        queued = [
            decision
            for call in recorder.record.await_args_list
            for decision in call.args[0]
            if decision.event_type == "queued"
        ]
        assert [decision.track_id for decision in queued] == [offered], (
            "only the review actually written counts as a question asked"
        )

    async def test_a_refreshed_pending_review_from_a_reimport_is_not_logged_again(
        self, mock_uow, mock_connector, review_setup
    ):
        """A row rewritten to keep its evidence fresh is not a second offer.

        The pending guard lets an unanswered review take fresher evidence, so a
        re-import returns it in `written` exactly like a brand-new one. Trusting
        `written` alone turns one question into one per import, all at p=1.0.
        """
        uow = mock_uow
        connector_repo = uow.get_connector_repository()
        connector_repo.ensure_connector_tracks.return_value = review_setup["ct_id_map"]
        recorder = uow.get_resolution_recorder()

        # Candidate 0 was queued by an earlier import and is still unanswered:
        # it is rewritten and returned (default echo), but already asked.
        asked_before = review_setup["tracks"][0].id
        fresh = review_setup["tracks"][1].id
        review_repo = uow.get_match_review_repository()
        review_repo.existing_review_keys.return_value = frozenset({
            (asked_before, review_setup["ct_ids"][0])
        })

        evaluation = EvaluationResult(
            accepted={}, review_candidates=review_setup["review_candidates"]
        )
        command = MatchAndIdentifyTracksCommand(
            user_id="test-user",
            tracklist=review_setup["tracklist"],
            connector="spotify",
            connector_instance=mock_connector,
        )
        use_case = MatchAndIdentifyTracksUseCase()

        with patch.object(
            MatchAndIdentifyTracksUseCase, "_evaluation_service", create=True
        ) as mock_eval:
            mock_eval.evaluate_raw_matches.return_value = evaluation
            result = await use_case.execute(command, uow)

        assert not result.errors
        written = review_repo.create_reviews_batch.call_args[0][0]
        assert len(written) == 2, "both rows are still written — evidence stays fresh"
        queued = [
            decision
            for call in recorder.record.await_args_list
            for decision in call.args[0]
            if decision.event_type == "queued"
        ]
        assert [decision.track_id for decision in queued] == [fresh], (
            "the re-offered review is not logged twice; the new one still is"
        )
