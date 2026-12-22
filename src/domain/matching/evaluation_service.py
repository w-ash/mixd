"""Pure domain service for track match evaluation.

This service contains ALL business logic for track matching decisions with zero external dependencies.
It operates only on domain entities and algorithms, applying business rules for match acceptance.

This replaces the business logic previously scattered across:
- TrackMatchingService.evaluate_raw_provider_matches()
- Infrastructure components that were incorrectly making business decisions
"""

from typing import cast
from uuid import UUID

from attrs import define

from src.domain.entities import Track
from src.domain.entities.track_mapping import MatchMethod
from src.domain.matching.algorithms import (
    InternalTrackData,
    ServiceTrackData,
    calculate_confidence,
)
from src.domain.matching.artist_equivalence import (
    EMPTY_EQUIVALENCE,
    ArtistEquivalence,
)
from src.domain.matching.config import MatchingConfig
from src.domain.matching.types import (
    ISRC_GRADE_METHODS,
    EvaluationResult,
    MatchResult,
    MatchResultsById,
    MatchZone,
    RawProviderMatch,
)


@define(frozen=True, slots=True)
class MatchEvaluationService:
    """Pure business logic for track matching and confidence scoring.

    This service encapsulates ALL business rules around track matching:
    - Confidence scoring algorithms via domain algorithms
    - Match acceptance thresholds (business rules)
    - Business logic for match evaluation
    - Batch processing logic

    It operates ONLY on domain entities and contains NO infrastructure concerns.
    Zero external dependencies - this is the heart of the matching domain.

    Named for matches rather than for tracks because the two threshold rules
    read nothing but ``confidence``: artist resolution zones its decisions
    through the same instance instead of re-deriving the bands from config.
    """

    config: MatchingConfig

    def should_accept_match(self, confidence: int, _match_method: MatchMethod) -> bool:
        """Business rule: auto-accept if above the upper threshold.

        Args:
            confidence: Calculated confidence score (0-100).
            match_method: Method used for matching ("isrc", "mbid", "artist_title").

        Returns:
            True if match should be auto-accepted.
        """
        return confidence >= self.config.auto_accept_threshold

    def should_review_match(self, confidence: int, _match_method: MatchMethod) -> bool:
        """Business rule: queue for review if in the gray zone.

        The gray zone is between review_threshold and auto_accept_threshold.
        Matches below review_threshold are auto-rejected.

        Args:
            confidence: Calculated confidence score (0-100).
            match_method: Method used for matching ("isrc", "mbid", "artist_title").

        Returns:
            True if match should be queued for human review.
        """
        return (
            self.config.review_threshold
            <= confidence
            < self.config.auto_accept_threshold
        )

    def zone_of(self, confidence: int, match_method: MatchMethod) -> MatchZone:
        """The decision zone the two threshold rules put a score in."""
        if self.should_accept_match(confidence, match_method):
            return "accept"
        if self.should_review_match(confidence, match_method):
            return "review"
        return "reject"

    def evaluate_single_match(
        self,
        track: Track,
        raw_match: RawProviderMatch,
        connector: str,
        *,
        artist_equivalence: ArtistEquivalence = EMPTY_EQUIVALENCE,
    ) -> MatchResult:
        """Evaluate a single track match using pure business logic.

        Args:
            track: Internal track entity
            raw_match: Raw data from infrastructure provider
            connector: Name of the external service connector
            artist_equivalence: Alias groups covering this batch's credited
                names. Per-batch data, not configuration — it stays off
                ``config`` so ``matcher_version`` does not move when the alias
                cache does. The default compares names as plain strings.

        Returns:
            MatchResult with confidence score and business decision
        """
        # Convert track to format expected by confidence algorithm
        internal_track_data: InternalTrackData = {
            "title": track.title,
            "artists": [artist.credited_name for artist in track.artists]
            if track.artists
            else [],
            "duration_ms": track.duration_ms,
            "isrc": track.isrc,
        }

        # Calculate confidence using pure domain algorithm
        confidence, evidence = calculate_confidence(
            internal_track_data,
            cast(ServiceTrackData, raw_match["service_data"]),
            raw_match["match_method"],
            self.config,
            artist_equivalence=artist_equivalence,
        )

        # Apply three-zone classification
        match_method = raw_match["match_method"]
        success = self.should_accept_match(confidence, match_method)
        review_required = not success and self.should_review_match(
            confidence, match_method
        )

        # ISRC-grade evidence with no duration comparison leaves the
        # duration-based suspect check structurally unreachable — such a
        # match cannot auto-accept; a human confirms it instead.
        if success and match_method in ISRC_GRADE_METHODS and evidence.duration_missing:
            success = False
            review_required = True

        # Create updated track with connector mapping if auto-accepted
        if success:
            updated_track = track.with_connector_track_id(
                connector, raw_match["connector_id"]
            )
        else:
            updated_track = track

        return MatchResult(
            track=updated_track,
            success=success,
            review_required=review_required,
            connector_id=raw_match["connector_id"],
            confidence=confidence,
            match_method=raw_match["match_method"],
            service_data=raw_match["service_data"],
            album=raw_match.get("album"),
            evidence=evidence,
        )

    def evaluate_raw_matches(
        self,
        tracks: list[Track],
        raw_matches: dict[UUID, RawProviderMatch],
        connector: str,
        *,
        artist_equivalence: ArtistEquivalence = EMPTY_EQUIVALENCE,
    ) -> EvaluationResult:
        """Evaluate raw provider matches using three-zone classification.

        Classifies each match into one of three zones:
        - **Auto-accept**: confidence >= auto_accept_threshold → accepted immediately
        - **Review**: review_threshold <= confidence < auto_accept_threshold → queued for human review
        - **Auto-reject**: confidence < review_threshold → returned as ``rejected``

        Rejections and no-matches are *returned*, not merely logged: they are
        the raw material of the negative cache, and a decision that only ever
        reached a log line is a decision the next import cannot learn from.
        This service stays pure — it names the outcomes, the seam persists them.

        Args:
            tracks: List of internal track entities.
            raw_matches: Raw match data from providers (no business logic applied).
            connector: Name of the external service connector.
            artist_equivalence: Alias groups covering this batch's credited
                names, compiled once by the caller and read by every score.

        Returns:
            EvaluationResult with all four outcomes: accepted, review
            candidates, rejected candidates, and tracks with no match at all.
        """
        accepted: MatchResultsById = {}
        review_candidates: MatchResultsById = {}
        rejected: list[MatchResult] = []
        no_match_track_ids: list[UUID] = []

        for track in tracks:
            if track.id not in raw_matches:
                no_match_track_ids.append(track.id)
                continue

            raw_match = raw_matches[track.id]

            match_result = self.evaluate_single_match(
                track=track,
                raw_match=raw_match,
                connector=connector,
                artist_equivalence=artist_equivalence,
            )

            if match_result.success:
                accepted[track.id] = match_result
            elif match_result.review_required:
                review_candidates[track.id] = match_result
            else:
                rejected.append(match_result)

        return EvaluationResult(
            accepted=accepted,
            review_candidates=review_candidates,
            rejected=rejected,
            no_match_track_ids=no_match_track_ids,
        )
