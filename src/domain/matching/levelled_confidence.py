"""Confidence scoring for artist and album identity resolution.

An artist or album match is decided on one piece of evidence: an id, or a
name. Each evidence level is priced at one
:class:`~src.domain.matching.probabilistic.ComparisonLevel`, so these scores
and the track score are the same currency.

The album levels are declared here and not in ``probabilistic``, because
``version`` hashes that whole module into the version of tracks and artists.
Albums have their own version, over the table and the cap below.
"""

from collections.abc import Mapping
from typing import Final

from .config import MatchingConfig
from .probabilistic import (
    ARTIST_ALIAS_NAME,
    ARTIST_ID_CONNECTOR,
    ARTIST_ID_MBID,
    ARTIST_NAME_LASTFM,
    ComparisonLevel,
    classify_artist,
    weight_to_confidence,
)
from .types import (
    AlbumEvidence,
    AlbumEvidenceLevel,
    ArtistEvidence,
    ArtistEvidenceLevel,
    LevelledEvidence,
)

_ARTIST_ID_LEVELS: Final[Mapping[ArtistEvidenceLevel, ComparisonLevel]] = {
    "connector_id": ARTIST_ID_CONNECTOR,
    "mbid": ARTIST_ID_MBID,
    "alias_name": ARTIST_ALIAS_NAME,
}
ALBUM_LEVELS: Final[Mapping[AlbumEvidenceLevel, ComparisonLevel]] = {
    "connector_id": ComparisonLevel(
        "album_id_connector", m_probability=0.99, u_probability=0.0001
    ),
    # A barcode names one edition across services. Labels do reuse one now and then.
    "barcode": ComparisonLevel(
        "album_barcode", m_probability=0.99, u_probability=0.0002
    ),
    # Editors assign the release group, and they merge and split it.
    "release_group": ComparisonLevel(
        "album_release_group", m_probability=0.99, u_probability=0.0005
    ),
    # The title without its edition, and the primary credit, are both equal. One
    # artist can use a title twice (Weezer), so this is weaker than any id.
    "stripped_title": ComparisonLevel(
        "album_stripped_title", m_probability=0.95, u_probability=0.005
    ),
}
# Last.fm has one page per album name string, so the weight lands in the review
# band, as the artist cap does.
ALBUM_LASTFM_CAP: Final = ComparisonLevel(
    "album_title_lastfm", m_probability=0.70, u_probability=0.30
)


def calculate_levelled_confidence[Level: str](
    table: Mapping[Level, ComparisonLevel],
    cap: ComparisonLevel,
    level: Level,
    *,
    similarity: float | None = None,
    lastfm: bool = False,
) -> LevelledEvidence[Level]:
    """Score one match on the level it was decided on.

    ``cap`` is the most that Last.fm evidence can weigh. It is a ceiling, not
    a floor: a weaker level keeps its own weight. ``similarity`` is recorded
    on the evidence and does not change the price; a table that grades by
    similarity has done so already.
    """
    match_weight = table[level].log_likelihood_ratio
    if lastfm:
        match_weight = min(match_weight, cap.log_likelihood_ratio)
    return LevelledEvidence(
        level=level,
        name_similarity=similarity,
        lastfm=lastfm,
        final_score=weight_to_confidence(match_weight),
        match_weight=match_weight,
    )


def calculate_artist_confidence(
    level: ArtistEvidenceLevel,
    *,
    name_similarity: float | None = None,
    lastfm: bool = False,
    config: MatchingConfig,
) -> ArtistEvidence:
    """Score one artist match.

    ``name_similarity`` (0.0-1.0) grades the ``name`` level on the scale the
    track side uses. The other levels do not rest on the string.
    """
    named = classify_artist(
        name_similarity,
        is_phonetic_match=False,
        high_similarity_threshold=config.high_similarity_threshold,
    )
    return calculate_levelled_confidence(
        {**_ARTIST_ID_LEVELS, "name": named},
        ARTIST_NAME_LASTFM,
        level,
        similarity=name_similarity,
        lastfm=lastfm,
    )


def calculate_album_confidence(
    level: AlbumEvidenceLevel, *, lastfm: bool = False
) -> AlbumEvidence:
    """Score one album match. No level is graded: a title agrees or it does not."""
    return calculate_levelled_confidence(
        ALBUM_LEVELS, ALBUM_LASTFM_CAP, level, lastfm=lastfm
    )
