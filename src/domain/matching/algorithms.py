"""Pure algorithms for track matching and confidence scoring.

These functions contain no external dependencies and implement the core business logic
for determining how well tracks match across different music services.
"""

from collections.abc import Callable, Sequence
from typing import Final, NotRequired, TypedDict

from attrs import define
from rapidfuzz import fuzz

from src.domain.entities.track_mapping import MatchMethod

from .artist_equivalence import ArtistEquivalence
from .config import MatchingConfig
from .isrc_validation import assess_isrc_match_reliability, compute_duration_diff_ms
from .probabilistic import (
    DURATION_MISSING,
    TITLE_EXACT,
    TITLE_MISMATCH,
    TITLE_MISSING,
    AttributeResult,
    ComparisonLevel,
    calculate_match_weight,
    classify_artist,
    classify_duration,
    classify_isrc,
    classify_title,
    weight_to_confidence,
)
from .text_normalization import (
    are_phonetic_matches,
    main_title,
    normalize_for_comparison,
)
from .types import ISRC_GRADE_METHODS, ConfidenceEvidence

# Tokens that mark a title as a variant of another release rather than a
# different song ("Paranoid Android" vs "Paranoid Android - Live").
#
# Public because it is part of the matcher-version surface: these markers decide
# variation-vs-mismatch title scoring without appearing anywhere in
# ``MatchingConfig``, so ``src.domain.matching.version`` has to hash them — and
# reaching into a module private to do that would make the hash's inputs a
# matter of import etiquette. Adding a marker here is what makes it hashed, not
# an edit in another file.
VARIATION_MARKERS: Final[frozenset[str]] = frozenset({
    "live",
    "remix",
    "acoustic",
    "demo",
    "remaster",
    "radio edit",
    "extended",
    "instrumental",
    "album version",
    "single version",
})


class InternalTrackData(TypedDict):
    title: str
    artists: list[str]
    duration_ms: NotRequired[int | None]
    isrc: NotRequired[str | None]


class ServiceTrackData(TypedDict):
    title: str
    artist: str
    duration_ms: NotRequired[int | None]


def _is_title_variation(lower1: str, lower2: str) -> bool:
    """Is one lowercase title the other plus a variation marker?

    "Paranoid Android" against "Paranoid Android - Live", either way round.
    """
    shorter, longer = sorted((lower1, lower2), key=len)
    if shorter not in longer:
        return False
    remaining = longer.replace(shorter, "")
    return any(marker in remaining for marker in VARIATION_MARKERS)


def calculate_title_similarity(
    title1: str, title2: str, config: MatchingConfig
) -> float:
    """Calculate title similarity accounting for variations like 'Live', 'Remix', etc.

    Applies text normalization (diacritics, equivalences) before comparison,
    then checks exact → variation → phonetic → fuzzy in descending confidence.
    """
    # Normalize titles for comparison
    lower1, lower2 = title1.lower(), title2.lower()

    # 1. Check if titles are identical (case-insensitive)
    if lower1 == lower2:
        return config.identical_similarity_score

    # 2. Check if one is contained in the other with variation markers
    if _is_title_variation(lower1, lower2):
        return config.variation_similarity_score

    # 3. Normalize (strip diacritics, equivalences) and check exact match.
    # Spaces don't count: "Twenty-One" and "Twenty One" differ in nothing else.
    norm1 = normalize_for_comparison(title1)
    norm2 = normalize_for_comparison(title2)

    if norm1.replace(" ", "") == norm2.replace(" ", ""):
        return config.identical_similarity_score

    # 4. Phonetic match (Metaphone) — intermediate tier
    if are_phonetic_matches(title1, title2):
        return config.phonetic_similarity_score

    # 5. Fuzzy match on normalized text for better cross-service comparison
    return fuzz.token_set_ratio(norm1, norm2) / 100.0


def _compare_titles(
    title1: str, title2: str, config: MatchingConfig
) -> tuple[float | None, ComparisonLevel]:
    """The similarity of two titles, and the level it falls in.

    The similarity is None when a side has no title: missing is neutral, not
    a mismatch.
    """
    if not (title1 and title2):
        return None, TITLE_MISSING
    similarity = calculate_title_similarity(title1, title2, config)
    return similarity, classify_title(
        similarity,
        is_phonetic_match=similarity == config.phonetic_similarity_score,
        is_variation=_is_title_variation(title1.lower(), title2.lower()),
        high_similarity_threshold=config.high_similarity_threshold,
    )


def titles_disagree(title1: str, title2: str, config: MatchingConfig) -> bool:
    """Do two titles name different songs?

    The main titles decide, so "Creep - Live" and "Karma Police - Live" don't
    agree on their suffix, and "Creep - Live" and "Creep (Demo)" don't
    disagree on it. A title that holds every word of the other always agrees
    ("Untitled #1 (Vaka)" and "Vaka"), and so does a missing one.
    """
    _, whole = _compare_titles(title1, title2, config)
    if whole is TITLE_EXACT:
        return False
    _, main = _compare_titles(main_title(title1), main_title(title2), config)
    return main is TITLE_MISMATCH


@define(frozen=True, slots=True)
class SimilarityResult[T]:
    """Result of selecting the best candidate by title similarity."""

    candidate: T
    similarity: float


def select_best_by_title_similarity[T](
    reference_title: str,
    candidates: Sequence[T],
    get_name: Callable[[T], str | None],
    config: MatchingConfig,
    *,
    min_similarity: float = 0.0,
) -> SimilarityResult[T] | None:
    """Select the candidate with the highest title similarity to *reference_title*.

    A candidate whose title disagrees loses to every one whose title doesn't.

    Generic over ``T`` so callers don't need to couple the domain to Pydantic
    models (Spotify) or any other concrete type.

    Args:
        reference_title: The title to compare against.
        candidates: Non-empty sequence of candidates to rank.
        get_name: Extracts the comparable name from a candidate (may return None).
        config: Matching configuration for similarity scoring.
        min_similarity: Reject the best candidate if its similarity is below this.

    Returns:
        ``SimilarityResult`` for the best candidate, or ``None`` if *candidates*
        is empty, all names are ``None``, or the best similarity is below
        *min_similarity*.
    """
    best: T | None = None
    best_rank = (False, -1.0)

    for candidate in candidates:
        name = get_name(candidate)
        if name is None:
            continue
        sim = calculate_title_similarity(reference_title, name, config)
        # Another song that shares a suffix can score above the right one.
        rank = (not titles_disagree(reference_title, name, config), sim)
        if rank > best_rank:
            best_rank = rank
            best = candidate

    _, best_sim = best_rank
    if best is None or best_sim < min_similarity:
        return None

    return SimilarityResult(candidate=best, similarity=best_sim)


def calculate_confidence(
    internal_track_data: InternalTrackData,
    service_track_data: ServiceTrackData,
    match_method: MatchMethod,
    config: MatchingConfig,
    *,
    artist_equivalence: ArtistEquivalence | None = None,
) -> tuple[int, ConfidenceEvidence]:
    """Calculate confidence score using Fellegi-Sunter probabilistic model.

    Each attribute comparison produces a log-likelihood ratio where rare
    agreements provide stronger evidence than common ones. The composite
    match weight is converted to a 0-100 confidence score via sigmoid.

    Args:
        internal_track_data: Data from our internal track representation.
        service_track_data: Data from external service.
        match_method: How the track was matched ("isrc", "mbid", "artist_title").
        config: Matching configuration.
        artist_equivalence: Known alias groups for the artist comparison. A
            hit scores as an exact artist agreement. ``None`` (the default)
            compares names as before.

    Returns:
        Tuple of (confidence_score, evidence).
    """
    # Get track attributes
    internal_title = internal_track_data.get("title", "")
    internal_artists = internal_track_data.get("artists", [])
    internal_duration = internal_track_data.get("duration_ms")

    service_title = service_track_data.get("title", "")
    service_artist = service_track_data.get("artist", "")
    service_duration = service_track_data.get("duration_ms")

    # ── 1. Title comparison ─────────────────────────────────────────────
    title_similarity, title_level = _compare_titles(
        internal_title, service_title, config
    )

    # ── 2. Artist comparison ────────────────────────────────────────────
    artist_similarity: float | None = None
    artist_is_phonetic = False

    if internal_artists and service_artist:
        internal_artist_norm = normalize_for_comparison(internal_artists[0])
        service_artist_norm = normalize_for_comparison(service_artist)

        if internal_artist_norm == service_artist_norm:
            artist_similarity = 1.0
        elif artist_equivalence is not None and artist_equivalence.same(
            internal_artists[0], service_artist
        ):
            # An alias link is identity-grade evidence, not a fuzzy near-miss:
            # "TEED" and the full name are the same act, and the pair scores
            # the same as if the two services had spelled it identically.
            artist_similarity = 1.0
        elif are_phonetic_matches(internal_artists[0], service_artist):
            artist_similarity = config.phonetic_similarity_score
            artist_is_phonetic = True
        else:
            artist_similarity = (
                fuzz.token_sort_ratio(internal_artist_norm, service_artist_norm) / 100.0
            )

    artist_level = classify_artist(
        artist_similarity,
        is_phonetic_match=artist_is_phonetic,
        high_similarity_threshold=config.high_similarity_threshold,
    )

    # ── 3. Duration comparison ──────────────────────────────────────────
    duration_diff_ms = compute_duration_diff_ms(internal_duration, service_duration)

    duration_level = classify_duration(duration_diff_ms)

    # ── 4. ISRC comparison ──────────────────────────────────────────────
    isrc_suspect = False
    isrc_matched = match_method in ISRC_GRADE_METHODS
    isrc_available = isrc_matched  # ISRC was available if it was used to match

    if isrc_matched:
        reliability = assess_isrc_match_reliability(duration_diff_ms)
        isrc_suspect = reliability.suspect

    isrc_level = classify_isrc(
        isrc_matched=isrc_matched,
        isrc_suspect=isrc_suspect,
        isrc_available=isrc_available,
    )

    # ── 5. Aggregate via Fellegi-Sunter ─────────────────────────────────
    attribute_results = [
        AttributeResult("title", title_level),
        AttributeResult("artist", artist_level),
        AttributeResult("duration", duration_level),
        AttributeResult("isrc", isrc_level),
    ]

    match_weight = calculate_match_weight(attribute_results)
    final_score = weight_to_confidence(match_weight)

    # Per-attribute contributions (log-likelihood ratios) for evidence display
    title_score = title_level.log_likelihood_ratio
    artist_score = artist_level.log_likelihood_ratio
    duration_score = duration_level.log_likelihood_ratio

    evidence = ConfidenceEvidence(
        base_score=final_score,  # In probabilistic model, base_score = final (no penalties)
        title_score=title_score,
        artist_score=artist_score,
        duration_score=duration_score,
        title_similarity=title_similarity if title_similarity is not None else 0.0,
        artist_similarity=artist_similarity if artist_similarity is not None else 0.0,
        duration_diff_ms=duration_diff_ms if duration_diff_ms is not None else 0,
        final_score=final_score,
        isrc_suspect=isrc_suspect,
        duration_missing=duration_level is DURATION_MISSING,
        match_weight=match_weight,
    )

    return final_score, evidence
