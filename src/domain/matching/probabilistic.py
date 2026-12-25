"""Fellegi-Sunter probabilistic scoring model for track identity resolution.

Replaces the additive base-minus-penalty model with log-likelihood ratio scoring.
Each attribute comparison produces a log-likelihood ratio where rare agreements
provide stronger evidence than common ones.

The model uses the Splink "comparison levels" pattern: each attribute is compared
at multiple granularity tiers (exact > phonetic > high fuzzy > low fuzzy > mismatch),
with each tier having its own m/u probabilities.

References:
    - Fellegi & Sunter (1969): "A Theory for Record Linkage"
    - Splink: https://moj-analytical-services.github.io/splink/
    - "(Almost) All of Entity Resolution": https://doi.org/10.1126/sciadv.abi8021
"""

import math
from typing import Final

from attrs import Factory, define, field

# Classification tier boundaries for fuzzy similarity and duration comparisons.
# These define where one ComparisonLevel ends and the next begins.
_MODERATE_SIMILARITY: Final[float] = 0.7
_DURATION_CLOSE_MS: Final = 1_000
_DURATION_NEAR_MS: Final = 3_000
_DURATION_MODERATE_MS: Final = 10_000

# The same boundaries as a public, ordered (name, value) view. They shape
# classification without appearing anywhere in ``MatchingConfig``, so
# ``src.domain.matching.version`` has to hash them — and reaching into module
# privates to do that would make the hash's inputs a matter of import
# etiquette. Exporting the view instead keeps "what the matcher version
# covers" a declared part of this module's surface: adding a boundary here is
# what makes it hashed, not an edit in another file.
TIER_BOUNDARIES: Final[tuple[tuple[str, float], ...]] = (
    ("moderate_similarity", _MODERATE_SIMILARITY),
    ("duration_close_ms", _DURATION_CLOSE_MS),
    ("duration_near_ms", _DURATION_NEAR_MS),
    ("duration_moderate_ms", _DURATION_MODERATE_MS),
)


def _derive_log_likelihood_ratio(self: ComparisonLevel) -> float:
    if self.u_probability <= 0 or self.m_probability <= 0:
        # Avoid log(0); treat as very strong/weak evidence
        if self.m_probability > 0:
            return 15.0  # Extremely strong evidence for match
        return -15.0  # Extremely strong evidence against match
    return math.log(self.m_probability / self.u_probability)


@define(frozen=True, slots=True)
class ComparisonLevel:
    """A single comparison outcome tier for an attribute.

    Each level has m-probability (P(agree at this level | true match)) and
    u-probability (P(agree at this level | random pair)). The log-likelihood
    ratio log(m/u) measures the discriminating power of this outcome.

    ``log_likelihood_ratio`` is derived once at construction rather than per
    access: the levels below are frozen module-level singletons, and every
    confidence evaluation reads the ratio several times.
    """

    name: str
    m_probability: float
    u_probability: float
    log_likelihood_ratio: float = field(
        init=False,
        default=Factory(_derive_log_likelihood_ratio, takes_self=True),
    )


@define(frozen=True, slots=True)
class AttributeResult:
    """Result of classifying an attribute comparison into a level."""

    attribute_name: str
    level: ComparisonLevel


# ── Title comparison levels ─────────────────────────────────────────────

TITLE_EXACT = ComparisonLevel("title_exact", m_probability=0.95, u_probability=0.005)
TITLE_PHONETIC = ComparisonLevel(
    "title_phonetic", m_probability=0.90, u_probability=0.01
)
TITLE_HIGH_FUZZY = ComparisonLevel(
    "title_high_fuzzy", m_probability=0.85, u_probability=0.02
)
TITLE_MODERATE_FUZZY = ComparisonLevel(
    "title_moderate_fuzzy", m_probability=0.70, u_probability=0.05
)
TITLE_VARIATION = ComparisonLevel(
    "title_variation", m_probability=0.30, u_probability=0.03
)
TITLE_MISMATCH = ComparisonLevel(
    "title_mismatch", m_probability=0.05, u_probability=0.60
)
TITLE_MISSING = ComparisonLevel(
    "title_missing", m_probability=0.50, u_probability=0.50
)  # Neutral — absence is uninformative under both hypotheses

# ── Artist comparison levels ────────────────────────────────────────────

ARTIST_EXACT = ComparisonLevel("artist_exact", m_probability=0.95, u_probability=0.002)
ARTIST_PHONETIC = ComparisonLevel(
    "artist_phonetic", m_probability=0.88, u_probability=0.01
)
ARTIST_HIGH_FUZZY = ComparisonLevel(
    "artist_high_fuzzy", m_probability=0.80, u_probability=0.03
)
ARTIST_LOW_FUZZY = ComparisonLevel(
    "artist_low_fuzzy", m_probability=0.60, u_probability=0.08
)
ARTIST_MISMATCH = ComparisonLevel(
    "artist_mismatch", m_probability=0.05, u_probability=0.70
)
ARTIST_MISSING = ComparisonLevel(
    "artist_missing", m_probability=0.50, u_probability=0.50
)  # Neutral — mirrors DURATION_MISSING

# ── Artist identity levels ──────────────────────────────────────────────
#
# These price artist-to-artist resolution, where the evidence is an
# identifier rather than a title/duration/ISRC tuple. They are the same
# Fellegi-Sunter currency as the levels above, so an artist decision and a
# track decision are comparable rather than each inventing a scale.

ARTIST_ID_CONNECTOR = ComparisonLevel(
    "artist_id_connector", m_probability=0.99, u_probability=0.0001
)
# Marginally weaker than a connector's own id: a service id is asserted by the
# service that owns the row, while an MBID is asserted by an external editor
# community, and an act with two Spotify pages is two artists on one MBID.
ARTIST_ID_MBID = ComparisonLevel(
    "artist_id_mbid", m_probability=0.99, u_probability=0.0002
)
# A curated alias link ("TEED" ↔ the full name) is identity-grade, on a par
# with the two services having spelled the name identically.
ARTIST_ALIAS_NAME = ComparisonLevel(
    "artist_alias_name", m_probability=0.95, u_probability=0.002
)
# The Last.fm cap. Last.fm shares one page per name string, so same-name
# artists co-mingle and its ``mbid`` flips with ``autocorrect`` — a name
# agreement there is evidence, never identity. The cap is a u-probability, not
# a literal score: a common agreement simply is not discriminating, and the
# sigmoid lands the resulting weight inside the review band (≈70) instead of a
# clamp bolted on after scoring.
ARTIST_NAME_LASTFM = ComparisonLevel(
    "artist_name_lastfm", m_probability=0.70, u_probability=0.30
)

# ── Duration comparison levels ──────────────────────────────────────────

DURATION_CLOSE = ComparisonLevel(
    "duration_close", m_probability=0.95, u_probability=0.10
)
DURATION_NEAR = ComparisonLevel("duration_near", m_probability=0.90, u_probability=0.15)
DURATION_MODERATE = ComparisonLevel(
    "duration_moderate", m_probability=0.70, u_probability=0.25
)
DURATION_MISMATCH = ComparisonLevel(
    "duration_mismatch", m_probability=0.15, u_probability=0.60
)
DURATION_MISSING = ComparisonLevel(
    "duration_missing", m_probability=0.50, u_probability=0.50
)

# ── ISRC comparison levels ──────────────────────────────────────────────

ISRC_EXACT = ComparisonLevel("isrc_exact", m_probability=0.99, u_probability=0.0001)
ISRC_SUSPECT = ComparisonLevel("isrc_suspect", m_probability=0.80, u_probability=0.001)
ISRC_ABSENT = ComparisonLevel(
    "isrc_absent", m_probability=0.50, u_probability=0.50
)  # Neutral


def classify_title(
    similarity: float | None,
    *,
    is_phonetic_match: bool,
    is_variation: bool,
    high_similarity_threshold: float = 0.9,
) -> ComparisonLevel:
    """Classify a title comparison into the appropriate level.

    Args:
        similarity: Raw similarity score (0.0-1.0), or None when either side
            has no title to compare (missing is neutral, not a mismatch).
        is_phonetic_match: Whether the titles match phonetically.
        is_variation: Whether a title variation was detected (live, remix, etc.).
        high_similarity_threshold: Threshold for "high fuzzy" tier.
    """
    if similarity is None:
        return TITLE_MISSING
    if similarity >= 1.0:
        return TITLE_EXACT
    if is_variation:
        return TITLE_VARIATION
    if is_phonetic_match:
        return TITLE_PHONETIC
    if similarity >= high_similarity_threshold:
        return TITLE_HIGH_FUZZY
    if similarity >= _MODERATE_SIMILARITY:
        return TITLE_MODERATE_FUZZY
    return TITLE_MISMATCH


def classify_artist(
    similarity: float | None,
    *,
    is_phonetic_match: bool,
    high_similarity_threshold: float = 0.9,
) -> ComparisonLevel:
    """Classify an artist comparison into the appropriate level.

    ``None`` similarity means either side has no artist to compare —
    neutral (missing), not a mismatch.
    """
    if similarity is None:
        return ARTIST_MISSING
    if similarity >= 1.0:
        return ARTIST_EXACT
    if is_phonetic_match:
        return ARTIST_PHONETIC
    if similarity >= high_similarity_threshold:
        return ARTIST_HIGH_FUZZY
    if similarity >= _MODERATE_SIMILARITY:
        return ARTIST_LOW_FUZZY
    return ARTIST_MISMATCH


def classify_duration(duration_diff_ms: int | None) -> ComparisonLevel:
    """Classify a duration comparison into the appropriate level."""
    if duration_diff_ms is None:
        return DURATION_MISSING
    if duration_diff_ms <= _DURATION_CLOSE_MS:
        return DURATION_CLOSE
    if duration_diff_ms <= _DURATION_NEAR_MS:
        return DURATION_NEAR
    if duration_diff_ms <= _DURATION_MODERATE_MS:
        return DURATION_MODERATE
    return DURATION_MISMATCH


def classify_isrc(
    *, isrc_matched: bool, isrc_suspect: bool, isrc_available: bool
) -> ComparisonLevel:
    """Classify an ISRC comparison into the appropriate level."""
    if not isrc_available:
        return ISRC_ABSENT
    if isrc_matched and isrc_suspect:
        return ISRC_SUSPECT
    if isrc_matched:
        return ISRC_EXACT
    return ISRC_ABSENT  # ISRC available but didn't match — neutral


def calculate_match_weight(results: list[AttributeResult]) -> float:
    """Sum log-likelihood ratios across all attribute comparisons.

    Returns:
        Raw match weight (log-odds). Positive = evidence for match,
        negative = evidence against match.
    """
    return sum(r.level.log_likelihood_ratio for r in results)


def weight_to_confidence(weight: float) -> int:
    """Convert raw match weight (log-odds) to 0-100 confidence score.

    Uses sigmoid function: P = 1 / (1 + exp(-weight)), then scales to 0-100.
    Monotonic and bounded.
    """
    probability = 1.0 / (1.0 + math.exp(-weight))
    return max(0, min(100, round(probability * 100)))
