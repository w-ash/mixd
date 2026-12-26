"""Pure domain types for track matching and confidence scoring.

These types represent the core concepts in our matching domain with zero external dependencies.
"""

from collections.abc import Awaitable, Callable, Mapping
from enum import Enum
from typing import Final, Literal, NotRequired, TypedDict
from uuid import UUID

from attrs import define, field

from src.domain.entities.album import ConnectorAlbumPlacement
from src.domain.entities.shared import JsonValue, empty_json_map
from src.domain.entities.track import Track
from src.domain.entities.track_mapping import MatchMethod
from src.domain.exceptions import ConnectorActionRequiredError

type ProgressCallback = Callable[[int, int, str], Awaitable[None]]
"""Async progress callback: (completed_count, total, description)."""

# Match methods that carry ISRC-grade evidence weight in scoring. "mbid" is
# included for a future *verified*-MBID path — since v0.8.18 the Last.fm
# provider no longer emits it (unverified Last.fm MBIDs are hints, not
# identity; see docs/backlog/identity-resolution-design-space.md FM1d).
ISRC_GRADE_METHODS: Final[tuple[MatchMethod, ...]] = ("isrc", "mbid")

type MatchZone = Literal[
    "accept",
    "review",
    "reject",
]
"""The three-zone classification a match decision falls into."""


class MatchFailureReason(Enum):
    """Reasons why a track match attempt failed.

    This enum provides structured failure classification to enable intelligent
    handling of different failure types by calling code.
    """

    NO_ISRC = "no_isrc"  # Track missing required ISRC code
    NO_METADATA = "no_metadata"  # Track missing title/artist data
    API_ERROR = "api_error"  # External service API failure
    NO_RESULTS = "no_results"  # Service found no matching tracks
    INVALID_RESPONSE = "invalid_response"  # Service returned malformed data


_NO_ANSWER: Final = frozenset({
    MatchFailureReason.API_ERROR,
    MatchFailureReason.INVALID_RESPONSE,
})
_NO_QUESTION: Final = frozenset({
    MatchFailureReason.NO_ISRC,
    MatchFailureReason.NO_METADATA,
})


@define(frozen=True, slots=True)
class MatchFailure:
    """Details of a track match failure.

    This class captures structured information about why a match attempt failed,
    enabling intelligent handling and comprehensive logging.
    """

    # ID of the track that failed to match; None for a track that never got
    # a database id (still counted and logged, just not addressable).
    track_id: UUID | None
    reason: MatchFailureReason  # Structured failure reason
    service: str  # Name of the external service ("spotify", "musicbrainz", "lastfm")
    method: str  # Match method attempted ("isrc", "artist_title", "mbid")
    details: str = ""  # Human-readable details about the failure
    exception_type: str = ""  # Exception class name for API errors


class RawProviderMatch(TypedDict):
    """Raw match data from external service providers.

    This structure contains the raw service data without any business logic applied.
    Infrastructure providers return this format, which is then processed by domain services.
    """

    connector_id: str  # External service ID (e.g., Spotify track ID)
    match_method: (
        MatchMethod  # How the match was found ("isrc", "artist_title", "mbid")
    )
    service_data: Mapping[str, JsonValue]  # Raw data from external service
    # The album edition and position the payload states; absent when it states none
    album: NotRequired[ConnectorAlbumPlacement]


@define(frozen=True, slots=True)
class ConfidenceEvidence:
    """Evidence used to calculate the confidence score.

    This class captures the details of how a confidence score was calculated,
    including similarity scores for different attributes and penalties applied.

    This is internal matching information that should be stored in
    track_mappings.confidence_evidence, never in connector_tracks.raw_metadata.
    """

    base_score: int
    title_score: float = 0.0
    artist_score: float = 0.0
    duration_score: float = 0.0
    title_similarity: float = 0.0
    artist_similarity: float = 0.0
    duration_diff_ms: int = 0
    final_score: int = 0
    isrc_suspect: bool = False
    duration_missing: bool = False
    match_weight: float = 0.0

    def as_dict(self) -> dict[str, object]:
        """Convert to dictionary for storage in track_mappings.confidence_evidence."""
        result: dict[str, object] = {
            "base_score": self.base_score,
            "title_score": round(self.title_score, 2),
            "artist_score": round(self.artist_score, 2),
            "duration_score": round(self.duration_score, 2),
            "title_similarity": round(self.title_similarity, 2),
            "artist_similarity": round(self.artist_similarity, 2),
            "duration_diff_ms": self.duration_diff_ms,
            "final_score": self.final_score,
        }
        if self.isrc_suspect:
            result["isrc_suspect"] = True
        if self.duration_missing:
            result["duration_missing"] = True
        if self.match_weight:
            result["match_weight"] = round(self.match_weight, 4)
        return result


type ArtistEvidenceLevel = Literal["connector_id", "mbid", "alias_name", "name"]
"""What an artist match was decided on, strongest first.

``connector_id`` — the service's own artist id, carried in track metadata or
linked by MusicBrainz. ``mbid`` — a MusicBrainz artist id. ``alias_name`` — a
curated alias links the two spellings. ``name`` — nothing but the name string.
"""


type AlbumEvidenceLevel = Literal[
    "connector_id", "barcode", "release_group", "stripped_title"
]
"""What an album match was decided on, strongest first.

``connector_id`` — the service's own album id. ``barcode`` — the UPC of one
edition. ``release_group`` — a MusicBrainz release group id.
``stripped_title`` — the title without its edition, and the primary credit.
"""


@define(frozen=True, slots=True)
class LevelledEvidence[Level: str]:
    """Evidence behind a match that one level decided.

    Artists and albums share it. Track evidence combines a title, a duration
    and an ISRC, and is :class:`ConfidenceEvidence`.
    """

    level: Level
    name_similarity: float | None = None
    # Whether Last.fm supplied the agreement — capped evidence, never identity.
    lastfm: bool = False
    final_score: int = field(kw_only=True)
    match_weight: float = field(kw_only=True)

    def as_dict(self) -> dict[str, object]:
        """Convert to dictionary for storage in a mapping's ``confidence_evidence``."""
        result: dict[str, object] = {
            "level": self.level,
            "final_score": self.final_score,
        }
        if self.name_similarity is not None:
            result["name_similarity"] = round(self.name_similarity, 2)
        if self.lastfm:
            result["lastfm"] = True
        if self.match_weight:
            result["match_weight"] = round(self.match_weight, 4)
        return result


type ArtistEvidence = LevelledEvidence[ArtistEvidenceLevel]
type AlbumEvidence = LevelledEvidence[AlbumEvidenceLevel]


def evidence_number(evidence: Mapping[str, object] | None, key: str) -> float | None:
    """A number out of stored ``as_dict`` evidence, or None when it holds none."""
    value = evidence.get(key) if evidence else None
    return float(value) if isinstance(value, int | float) else None


def final_score_of(evidence: Mapping[str, object] | None) -> float | None:
    """The matcher's raw final score out of stored evidence, when it recorded one."""
    return evidence_number(evidence, "final_score")


@define(frozen=True, slots=True)
class MatchResult:
    """Result of track identity resolution with clean separation of concerns.

    This class represents a match between an internal track and an external service,
    containing both the match assessment and service-specific data.

    - Match assessment: Stored in track_mappings (confidence, method, evidence)
    - Service data: Stored in connector_tracks.raw_metadata
    """

    track: Track
    success: bool
    review_required: bool = False
    connector_id: str = ""  # ID in the target system
    confidence: int = 0
    match_method: MatchMethod = field(kw_only=True)
    service_data: Mapping[str, JsonValue] = field(
        factory=empty_json_map
    )  # Data from external service
    album: ConnectorAlbumPlacement | None = None  # Carried to the mapping spec
    evidence: ConfidenceEvidence | None = None  # Evidence for confidence calculation

    @property
    def evidence_dict(self) -> dict[str, object] | None:
        """Serialize evidence for DB storage, returning None when absent."""
        return self.evidence.as_dict() if self.evidence else None

    @property
    def zone(self) -> MatchZone:
        """Which of the three decision zones this match landed in.

        Derived from the two booleans the evaluation already set rather than
        re-thresholding against a config — the zone must be whatever the
        decision actually was, not what a second reading of the numbers would
        conclude. Recorded on every resolution event because it is the stratum
        label future calibration needs and cannot recover afterwards.
        """
        if self.success:
            return "accept"
        if self.review_required:
            return "review"
        return "reject"


# Type alias for match results by ID (defined after MatchResult class)
MatchResultsById = dict[UUID, MatchResult]


@define(frozen=True, slots=True)
class EvaluationResult:
    """Every outcome of one evaluation pass, including the negative ones.

    ``rejected`` and ``no_match_track_ids`` exist because the two outcomes the
    pipeline used to *discard* are the two the negative cache is made of. A
    below-threshold candidate that leaves no trace gets re-fetched, re-scored
    and re-rejected on every subsequent import — the user sees the same wrong
    match proposed forever and the provider is asked a question mixd already
    answered (FM5c). ``rejected`` is a list rather than a by-track map because
    one track can accumulate several distinct rejected candidates over time,
    and each is its own cannot-link fact.
    """

    accepted: MatchResultsById = field(factory=dict)
    review_candidates: MatchResultsById = field(factory=dict)
    rejected: list[MatchResult] = field(factory=list)
    # Tracks the provider returned nothing at all for — distinct from a
    # rejection, which names a candidate that was considered and refused.
    no_match_track_ids: list[UUID] = field(factory=list)


@define(frozen=True, slots=True)
class ProviderMatchResult:
    """Result of provider match attempt including both successes and failures.

    This replaces the simple dict return type from providers to capture both
    successful matches and structured failure information.
    """

    matches: dict[UUID, RawProviderMatch] = field(factory=dict)  # Successful matches
    failures: list[MatchFailure] = field(factory=list)  # Failed match attempts
    # What ended the search before its end: the user has to act first. The matches
    # and the misses until then hold, and every other song is unanswered.
    refusal: ConnectorActionRequiredError | None = None

    @property
    def not_asked(self) -> set[UUID]:
        """The songs that mixd knows too little of to ask the service about."""
        return {
            failure.track_id
            for failure in self.failures
            if failure.track_id is not None and failure.reason in _NO_QUESTION
        }

    @property
    def unanswered(self) -> dict[UUID, str]:
        """The songs that the service gave no usable answer for, each with the reason.

        It may have them, so this is no miss.
        """
        return {
            failure.track_id: failure.details or failure.exception_type
            for failure in self.failures
            if failure.track_id is not None and failure.reason in _NO_ANSWER
        }

    @property
    def total_attempts(self) -> int:
        """Total number of match attempts (successes + failures)."""
        return len(self.matches) + len(self.failures)

    @property
    def success_rate(self) -> float:
        """Success rate as a float between 0.0 and 1.0."""
        if self.total_attempts == 0:
            return 0.0
        return len(self.matches) / self.total_attempts
