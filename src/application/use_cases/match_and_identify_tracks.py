"""Match and identify tracks using the new unambiguous identity pipeline.

This use case serves as the **SOLE ORCHESTRATOR** for Identity Resolution in the system.
It coordinates the complete track identity resolution workflow while delegating all
business logic to the domain layer and all infrastructure concerns to the infrastructure layer.

This replaces MatchTracksUseCase and will become the single way to resolve track identities.
"""

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from attrs import define, field

from src.application.services.progress_broker import ProgressBroker
from src.application.utilities.timing import ExecutionTimer
from src.config import create_evaluation_service, get_logger
from src.config.logging import logging_context
from src.domain.entities.match_review import MatchReview
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import ConnectorActionRequiredError
from src.domain.matching.evaluation_service import MatchEvaluationService
from src.domain.matching.types import (
    ISRC_GRADE_METHODS,
    EvaluationResult,
    MatchResultsById,
    ProviderMatchResult,
    RawProviderMatch,
)
from src.domain.repositories.resolution import (
    ResolutionDecision,
    ResolutionRecorderProtocol,
    rejection_candidates,
)
from src.domain.repositories.track import TrackIdentityServiceProtocol
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


def _credited_names(
    tracks: list[Track], raw_matches: dict[UUID, RawProviderMatch]
) -> list[str]:
    """Every artist name this batch compares — both sides of the scoring pair.

    The alias lookup needs the library spelling and the service spelling: one
    of the two carries the alias row, and which one is not knowable up front.
    """
    names = [artist.credited_name for track in tracks for artist in track.artists]
    for raw_match in raw_matches.values():
        artist = raw_match["service_data"].get("artist")
        if isinstance(artist, str):
            names.append(artist)
    return names


@define(frozen=True, slots=True)
class MatchAndIdentifyTracksCommand:
    """Input parameters for track identity resolution operation.

    Args:
        user_id: Authenticated user's ID (for data scoping).
        tracklist: Tracks to resolve identities for.
        connector: Name of the music service (e.g., "spotify", "lastfm").
        connector_instance: API client instance for the service.
        max_age_hours: Cache expiration time. None means use any cached data.
        additional_options: Service-specific configuration parameters.
        progress_broker: Optional progress manager for sub-operation tracking.
        parent_operation_id: Parent operation ID for sub-operation nesting.
    """

    user_id: str
    tracklist: TrackList
    connector: str
    connector_instance: object  # Dynamic connector — type varies by service
    max_age_hours: float | None = None
    additional_options: dict[str, object] = field(factory=dict)
    progress_broker: ProgressBroker | None = None
    parent_operation_id: str | None = None

    def __attrs_post_init__(self) -> None:
        """Validates required parameters are provided."""
        if not self.tracklist:
            raise ValueError("TrackList cannot be None")
        if not self.tracklist.tracks:
            # Empty tracklist is valid - return early in use case
            pass
        if not self.connector:
            raise ValueError("Connector name must be specified")
        if not self.connector_instance:
            raise ValueError("Connector instance must be provided")


@define(frozen=True, slots=True)
class MatchAndIdentifyTracksResult:
    """Results from track identity resolution operation.

    Attributes:
        identity_mappings: Map of track database ID to match results.
        track_count: Total number of tracks processed.
        resolved_count: Number of tracks successfully matched and identified.
        unanswered: The tracks that the service gave no answer for, with the reason.
            It may have them. A track in no field is not there, as far as mixd knows.
        waiting: The tracks that the service didn't have, and was not asked for again,
            each with the time when it will be.
        execution_time_ms: Time taken to complete the operation.
        errors: List of error messages if any tracks failed to resolve.
    """

    identity_mappings: MatchResultsById
    track_count: int
    resolved_count: int
    unanswered: Mapping[UUID, str] = field(factory=dict[UUID, str])
    waiting: Mapping[UUID, datetime] = field(factory=dict[UUID, datetime])
    execution_time_ms: int = 0
    errors: list[str] = field(factory=list)


@define(slots=True)
class MatchAndIdentifyTracksUseCase:
    """The SOLE ORCHESTRATOR for Identity Resolution in the system.

    This use case implements the new unambiguous identity pipeline by:
    1. Fetching existing track mappings from database
    2. Getting raw matches from infrastructure providers (no business logic)
    3. Delegating ALL business decisions to domain MatchEvaluationService
    4. Persisting successful identity mappings back to database
    5. Remembering the tracks that still have no id at the service, which are not
       asked for again before their clock is due
    6. Controlling transaction boundaries based on business outcomes

    Key Principles:
    - **Single Responsibility**: ONLY handles Identity Resolution workflow
    - **Domain Delegation**: ALL business logic goes to MatchEvaluationService
    - **Infrastructure Coordination**: Orchestrates raw data providers without decisions
    - **Transaction Control**: Manages database persistence and rollback decisions
    - **Clean Architecture**: Follows dependency flow Infrastructure → Application → Domain

    This replaces:
    - MatchTracksUseCase (will be deleted in Phase 2)
    - All scattered identity resolution logic in import services
    - Direct domain service usage in infrastructure components
    """

    # Domain services injected as class attributes - pure business logic delegation
    _evaluation_service: MatchEvaluationService = field(init=False)

    def __attrs_post_init__(self) -> None:
        self._evaluation_service = create_evaluation_service()

    async def execute(
        self, command: MatchAndIdentifyTracksCommand, uow: UnitOfWorkProtocol
    ) -> MatchAndIdentifyTracksResult:
        """Orchestrates track identity resolution with unambiguous pipeline.

        Args:
            command: Parameters including tracks, service connector, and options.
            uow: Unit of work providing access to repositories and services.

        Returns:
            Comprehensive resolution results with success counts, timing, and errors.

        Raises:
            ConnectorActionRequiredError: If the user has to act first, for example
                to sign in to the service again. What the service answered before is
                stored, and the caller commits it.
        """
        timer = ExecutionTimer()

        with logging_context(
            operation="match_and_identify_tracks",
            connector=command.connector,
            track_count=len(command.tracklist.tracks),
        ):
            logger.info(
                f"Starting track identity resolution for {len(command.tracklist.tracks)} tracks"
            )

            # Business rule: empty tracklist is valid, return early
            if not command.tracklist.tracks:
                return MatchAndIdentifyTracksResult(
                    identity_mappings={},
                    track_count=0,
                    resolved_count=0,
                    execution_time_ms=timer.stop(),
                    errors=[],
                )

            tracks = command.tracklist.tracks

            try:
                return await self._resolve_identities(command, uow, tracks, timer)

            except ConnectorActionRequiredError:
                raise
            except Exception as e:
                error_msg = f"Track identity resolution failed: {e}"
                logger.error(error_msg)

                return MatchAndIdentifyTracksResult(
                    identity_mappings={},
                    track_count=len(command.tracklist.tracks),
                    resolved_count=0,
                    unanswered=dict.fromkeys((t.id for t in tracks), error_msg),
                    execution_time_ms=timer.stop(),
                    errors=[error_msg],
                )

    async def _resolve_identities(
        self,
        command: MatchAndIdentifyTracksCommand,
        uow: UnitOfWorkProtocol,
        tracks: list[Track],
        timer: ExecutionTimer,
    ) -> MatchAndIdentifyTracksResult:
        """Run the identity-resolution pipeline and build the success result.

        Extracted from ``execute`` so the protective ``try`` clause stays small;
        the same statements remain guarded by the caller's broad ``except``.
        """
        # STEP 1: Get existing identity mappings from database
        track_identity_service = uow.get_track_identity_service()
        track_ids = [t.id for t in tracks]

        existing_mappings = await track_identity_service.get_existing_identity_mappings(
            track_ids, command.connector
        )

        # STEP 2: Find tracks that need new identity resolution
        unmapped = [t for t in tracks if t.id not in existing_mappings]
        recorder = uow.get_resolution_recorder()
        waiting = await recorder.not_to_ask_for(
            unmapped, user_id=command.user_id, connector_name=command.connector
        )
        tracks_needing_resolution = [t for t in unmapped if t.id not in waiting]
        unanswered: dict[UUID, str] = {}
        identity_mappings = existing_mappings

        if tracks_needing_resolution:
            logger.info(
                f"Need to resolve {len(tracks_needing_resolution)} new track identities"
            )

            # STEP 3: Get raw matches from infrastructure (no business logic)
            answers = await self._fetch_raw_matches_with_progress(
                track_identity_service=track_identity_service,
                tracks=tracks_needing_resolution,
                command=command,
            )
            unanswered = answers.unanswered

            # STEP 4: Decide, and write it down. A failure here leaves the caller's
            # transaction usable: this use case reports it and returns.
            async with uow.savepoint():
                stored = await self._store_answers(
                    answers, tracks_needing_resolution, command, uow
                )
            if answers.refusal is not None:
                raise answers.refusal

            identity_mappings = {**existing_mappings, **stored}
        else:
            logger.info("No track to look for", waiting=len(waiting))

        resolved_count = len(identity_mappings)

        logger.info(
            f"Successfully resolved {resolved_count} out of {len(tracks)} track identities"
        )

        return MatchAndIdentifyTracksResult(
            identity_mappings=identity_mappings,
            track_count=len(command.tracklist.tracks),
            resolved_count=resolved_count,
            unanswered={
                track_id: reason
                for track_id, reason in unanswered.items()
                if track_id not in identity_mappings
            },
            waiting=waiting,
            execution_time_ms=timer.stop(),
            errors=[],
        )

    async def _store_answers(
        self,
        answers: ProviderMatchResult,
        asked: list[Track],
        command: MatchAndIdentifyTracksCommand,
        uow: UnitOfWorkProtocol,
    ) -> MatchResultsById:
        """Judge what the service answered, and store it. Gives the new mappings."""
        # The lookup can take minutes, and a merge deletes a track.
        still_there = await uow.get_track_repository().hold_existing([
            t.id for t in asked
        ])
        unknown = (
            answers.unanswered.keys() | answers.not_asked
        ) - answers.matches.keys()
        tracks = [t for t in asked if t.id in still_there and t.id not in unknown]
        raw_matches = {
            track_id: match
            for track_id, match in answers.matches.items()
            if track_id in still_there
        }

        # Compile the batch's alias groups. A service that states "TEED" where the
        # library says "Totally Enormous Extinct Dinosaurs" otherwise scores an
        # artist mismatch and drags the whole track match down with it.
        artist_equivalence = (
            await uow.get_artist_alias_repository().get_artist_equivalence(
                _credited_names(tracks, raw_matches)
            )
        )

        # ALL business logic goes through the domain service
        evaluation = self._evaluation_service.evaluate_raw_matches(
            tracks=tracks,
            raw_matches=raw_matches,
            connector=command.connector,
            artist_equivalence=artist_equivalence,
        )

        # Persist auto-accepted identity mappings
        stored: MatchResultsById = {}
        if evaluation.accepted:
            stored = await uow.get_track_identity_service().persist_identity_mappings(
                evaluation.accepted, command.connector
            )
            logger.info(f"Persisted {len(stored)} new identity mappings")

        # Persist review candidates to match_reviews table
        if evaluation.review_candidates:
            await self._persist_review_candidates(
                evaluation.review_candidates,
                command.connector,
                uow,
                user_id=command.user_id,
            )

        # Remember what was refused. Without it, every import would re-fetch,
        # re-score and re-refuse the same candidates, and propose the same wrong
        # match forever.
        await self._record_negative_outcomes(evaluation, command, uow)

        # A track that was asked for and has no id waits.
        recorder = uow.get_resolution_recorder()
        _ = await recorder.forget_not_on_service(
            list(stored), user_id=command.user_id, connector_name=command.connector
        )
        _ = await recorder.remember_not_on_service(
            [t for t in tracks if t.id not in stored],
            user_id=command.user_id,
            connector_name=command.connector,
        )
        return stored

    async def _fetch_raw_matches_with_progress(
        self,
        track_identity_service: TrackIdentityServiceProtocol,
        tracks: list[Track],
        command: MatchAndIdentifyTracksCommand,
    ) -> ProviderMatchResult:
        """Fetch raw matches with optional progress sub-operation tracking.

        Creates a sub-operation on the progress manager when available, threads
        the callback to the matching provider, and ensures proper completion/failure
        status reporting.

        Args:
            track_identity_service: The TrackIdentityServiceProtocol instance from UoW.
            tracks: Tracks needing identity resolution.
            command: The command containing connector and progress configuration.

        Returns:
            The provider's raw matches and failures, and what ended it early.
        """
        from src.application.services.sub_operation_progress import (
            complete_sub_operation,
            create_sub_operation,
        )
        from src.domain.entities.progress import OperationStatus

        progress_callback = None
        sub_op_id: str | None = None
        try:
            if command.progress_broker and command.parent_operation_id:
                sub_op_id, progress_callback = await create_sub_operation(
                    command.progress_broker,
                    description=f"Matching tracks to {command.connector}",
                    total_items=len(tracks),
                    parent_operation_id=command.parent_operation_id,
                    phase="match",
                    node_type="enricher",
                )

            raw_matches = await track_identity_service.get_raw_external_matches(
                tracks,
                command.connector,
                command.connector_instance,
                progress_callback=progress_callback,
                **command.additional_options,
            )

            if command.progress_broker and sub_op_id:
                await complete_sub_operation(
                    command.progress_broker,
                    sub_op_id,
                    OperationStatus.FAILED
                    if raw_matches.refusal
                    else OperationStatus.COMPLETED,
                )
        except Exception:
            if command.progress_broker and sub_op_id:
                await complete_sub_operation(
                    command.progress_broker, sub_op_id, OperationStatus.FAILED
                )
            raise
        else:
            return raw_matches

    @staticmethod
    async def _record_negative_outcomes(
        evaluation: EvaluationResult,
        command: MatchAndIdentifyTracksCommand,
        uow: UnitOfWorkProtocol,
    ) -> None:
        """Log and cache the two outcomes the pipeline used to discard.

        Rejections by identifier become sticky cannot-link constraints; a refused
        name search and a no-match become events only.
        """
        if not evaluation.rejected and not evaluation.no_match_track_ids:
            return
        recorder = uow.get_resolution_recorder()
        connector = command.connector

        # A refused name search says nothing about a later match by identifier,
        # and a remembered pair would block that too.
        rejections = rejection_candidates(
            match
            for match in evaluation.rejected
            if match.match_method in ISRC_GRADE_METHODS
        )
        decisions = [
            ResolutionDecision(
                event_type="rejected",
                connector_name=connector,
                track_id=match.track.id,
                confidence=match.confidence,
                score=match.evidence.final_score if match.evidence else None,
                zone=match.zone,
                payload={"connector_id": match.connector_id},
            )
            for match in evaluation.rejected
        ]
        decisions.extend(
            ResolutionDecision(
                event_type="no_match",
                connector_name=connector,
                track_id=track_id,
                zone="reject",
            )
            for track_id in evaluation.no_match_track_ids
        )

        _ = await recorder.record(decisions, user_id=command.user_id)
        if rejections:
            _ = await recorder.remember_rejections(
                rejections, user_id=command.user_id, connector_name=connector
            )

    async def _persist_review_candidates(
        self,
        review_candidates: MatchResultsById,
        connector: str,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
    ) -> int:
        """Persist review-zone matches to the match_reviews table.

        Three phases: drop pairs the cannot-link store already refuses, ensure
        connector_tracks rows exist (required FK), then batch-insert MatchReview
        records. Returns count of reviews created.

        The queue consults the same store the auto-accept path does, and for the
        same reason: a pair a human already looked at and rejected must not come
        back as a question. Asking it again is worse here than on the accept
        path — the accept path merely writes a mapping nobody sees, while the
        queue spends the user's attention on a verdict they already gave.
        """
        connector_repo = uow.get_connector_repository()
        recorder = uow.get_resolution_recorder()

        review_candidates = await self._drop_rejected_review_pairs(
            review_candidates, connector, recorder, user_id=user_id
        )
        if not review_candidates:
            return 0

        # Phase 1: Ensure connector_tracks rows exist for each review candidate
        tracks_data = [
            {
                "connector_id": match.connector_id,
                "title": match.service_data.get("title", match.track.title),
                "artists": match.service_data.get(
                    "artists", [a.credited_name for a in match.track.artists]
                ),
                "album": match.service_data.get("album"),
                "duration_ms": match.service_data.get("duration_ms"),
                "isrc": match.service_data.get("isrc"),
                "release_date": match.service_data.get("release_date"),
                "raw_metadata": match.service_data,
            }
            for match in review_candidates.values()
        ]

        ct_id_map = await connector_repo.ensure_connector_tracks(connector, tracks_data)

        # Phase 2: Build MatchReview entities and batch-persist
        reviews: list[MatchReview] = []
        queued_by_key: dict[tuple[UUID, UUID], ResolutionDecision] = {}
        for track_id, match in review_candidates.items():
            ct_id = ct_id_map.get((connector, match.connector_id))
            if ct_id is None:
                logger.warning(
                    "connector_track not found after upsert",
                    connector=connector,
                    connector_id=match.connector_id,
                )
                continue

            reviews.append(
                MatchReview(
                    track_id=track_id,
                    user_id=user_id,
                    connector_name=connector,
                    connector_track_id=ct_id,
                    match_method=match.match_method,
                    confidence=match.confidence,
                    match_weight=match.evidence.match_weight if match.evidence else 0.0,
                    confidence_evidence=match.evidence_dict,
                )
            )
            queued_by_key[track_id, ct_id] = ResolutionDecision(
                event_type="queued",
                connector_name=connector,
                connector_track_id=ct_id,
                track_id=track_id,
                confidence=match.confidence,
                score=match.evidence.final_score if match.evidence else None,
                zone=match.zone,
                # Queue admission is deterministic today — every gray-zone
                # match that is actually offered is offered with probability
                # 1.0. The field exists for a future randomly-sampled stratum,
                # which calibration needs alongside the queue (review rejects
                # are adversarial near-misses and would bias an estimate on
                # their own).
                selection_probability=1.0,
            )

        review_repo = uow.get_match_review_repository()
        preexisting = await review_repo.existing_review_keys(list(queued_by_key))
        written = await review_repo.create_reviews_batch(reviews)
        # Log only the questions actually asked, which `written` alone cannot
        # tell us. A candidate whose review the user already answered is skipped
        # by the pending guard, so recording it as `queued` would seed the
        # queue-admission stratum with an offer that never happened. But a
        # still-pending review comes *back* in `written` on every re-import —
        # by design, so its evidence stays fresh — and counting each refresh as
        # a fresh offer multiplies one question into N. Both errors land at a
        # stated probability of 1.0, precisely the number calibration trusts.
        # Pre-existence of any status is the right predicate: a non-pending row
        # never reaches `written` anyway, so this only ever subtracts repeats.
        queued = [
            decision
            for review in written
            if (
                decision := queued_by_key.get((
                    review.track_id,
                    review.connector_track_id,
                ))
            )
            is not None
            and (review.track_id, review.connector_track_id) not in preexisting
        ]
        _ = await recorder.record(queued, user_id=user_id)

        logger.info(
            "Persisted review candidates",
            review_count=len(written),
            queued_events=len(queued),
            connector=connector,
        )
        return len(written)

    @staticmethod
    async def _drop_rejected_review_pairs(
        review_candidates: MatchResultsById,
        connector: str,
        recorder: ResolutionRecorderProtocol,
        *,
        user_id: str,
    ) -> MatchResultsById:
        """Filter review candidates through the cannot-link store.

        Same digest and matcher-version semantics as the accept path's
        ``_drop_rejected_pairs`` — one store, one set of expiry rules, so a
        rejection cannot be honoured by one consumer and ignored by the other.
        """
        if not review_candidates:
            return review_candidates
        suppressed = await recorder.active_rejections(
            rejection_candidates(review_candidates.values()),
            user_id=user_id,
            connector_name=connector,
        )
        if not suppressed:
            return review_candidates

        kept = {
            track_id: match
            for track_id, match in review_candidates.items()
            if (match.connector_id, match.track.id) not in suppressed
        }
        logger.info(
            "Suppressed previously-rejected review candidates",
            connector=connector,
            suppressed=len(review_candidates) - len(kept),
            proposed=len(review_candidates),
        )
        return kept
