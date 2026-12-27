"""Tests for MatchEvaluationService — three-zone classification.

Validates auto-accept, review, and auto-reject business rules,
single match evaluation, and batch evaluation of raw provider matches.
"""

import pytest

from src.config import create_matching_config
from src.domain.entities.album import ConnectorAlbumPlacement
from src.domain.entities.album_facts import AlbumFacts
from src.domain.matching.config import MatchingConfig
from src.domain.matching.evaluation_service import MatchEvaluationService
from src.domain.matching.types import RawProviderMatch
from tests.fixtures import make_track

config = create_matching_config()


def _make_raw_match(
    connector_id: str = "ext:123",
    match_method: str = "isrc",
    title: str = "Test Song",
    artist: str = "Test Artist",
    duration_ms: int | None = 240_000,
) -> RawProviderMatch:
    """Create a RawProviderMatch with sensible defaults for testing."""
    return RawProviderMatch(
        connector_id=connector_id,
        match_method=match_method,
        service_data={
            "title": title,
            "artist": artist,
            "duration_ms": duration_ms,
        },
    )


class TestThreeZoneClassification:
    """Accept at or above 85, review from 50 up to 85, reject below 50."""

    @pytest.mark.parametrize(
        ("confidence", "accept", "review"),
        [
            (100, True, False),
            (85, True, False),  # the accept bound belongs to accept only
            (84, False, True),
            (67, False, True),
            (50, False, True),  # the review bound is inclusive
            (49, False, False),
            (0, False, False),
        ],
    )
    def test_each_score_falls_in_exactly_one_zone(
        self, confidence: int, accept: bool, review: bool
    ):
        service = MatchEvaluationService(
            config=MatchingConfig(
                identical_similarity_score=1.0,
                variation_similarity_score=0.6,
                auto_accept_threshold=85,
                review_threshold=50,
                high_similarity_threshold=0.9,
                phonetic_similarity_score=0.85,
            )
        )

        assert service.should_accept_match(confidence) is accept
        assert service.should_review_match(confidence) is review


class TestEvaluateSingleMatch:
    """Test single-match evaluation with confidence scoring and track updates."""

    def setup_method(self) -> None:
        self.service = MatchEvaluationService(config=config)

    def test_successful_isrc_match_returns_high_confidence(self):
        """High-quality ISRC match should succeed with high confidence."""
        track = make_track(
            1, title="Paranoid Android", artist="Radiohead", duration_ms=240_000
        )
        raw_match = _make_raw_match(
            connector_id="spotify:abc",
            match_method="isrc",
            title="Paranoid Android",
            artist="Radiohead",
            duration_ms=240_000,
        )

        result = self.service.evaluate_single_match(track, raw_match, "spotify")

        # The model owns the exact score; this contract is clearing the accept bar.
        assert result.confidence >= 85
        assert result.success is True
        assert result.review_required is False
        assert result.connector_id == "spotify:abc"
        assert result.match_method == "isrc"

    def test_successful_match_updates_track_with_connector_id(self):
        """Accepted match should produce an updated track with the connector mapping."""
        track = make_track(1, duration_ms=240_000)
        raw_match = _make_raw_match(connector_id="spotify:xyz", match_method="isrc")

        result = self.service.evaluate_single_match(track, raw_match, "spotify")

        assert result.success is True
        assert result.track.connector_track_identifiers.get("spotify") == "spotify:xyz"

    def test_the_album_the_service_states_stays_with_the_match(self):
        """The mapping write puts the track on it."""
        album = ConnectorAlbumPlacement(
            album_identifier="al-1",
            title="Swim",
            artists=(),
            facts=AlbumFacts(),
            disc_number=1,
            track_number=1,
        )
        raw_match: RawProviderMatch = {**_make_raw_match(), "album": album}

        result = self.service.evaluate_single_match(
            make_track(1, duration_ms=240_000), raw_match, "spotify"
        )

        assert result.album == album

    def test_rejected_match_preserves_original_track(self):
        """Rejected match should return the original track unchanged."""
        track = make_track(1, title="Song A", artist="Artist A", duration_ms=240_000)
        raw_match = _make_raw_match(
            match_method="artist_title",
            title="Completely Different Song",
            artist="Completely Different Artist",
            duration_ms=500_000,
        )

        result = self.service.evaluate_single_match(track, raw_match, "spotify")

        assert result.success is False
        assert result.track is track  # Same object, not modified

    def test_a_doubtful_name_match_goes_to_a_person(self):
        """One title by two names, at two lengths: a cover, or an alias."""
        track = make_track(1, title="Hurt", artist="Johnny Cash", duration_ms=218_000)
        raw_match = _make_raw_match(
            match_method="artist_title",
            title="Hurt",
            artist="Nine Inch Nails",
            duration_ms=373_000,
        )

        result = self.service.evaluate_single_match(track, raw_match, "spotify")

        assert 50 <= result.confidence < 85
        assert (result.success, result.review_required) == (False, True)
        assert result.track is track

    def test_isrc_match_without_duration_cannot_auto_accept(self):
        """ISRC-grade evidence with no duration comparison routes to review.

        The duration-based suspect check (assess_isrc_match_reliability) is
        structurally unreachable without a duration on both sides — the match
        may score at 100, but a human confirms it instead of auto-accepting.
        """
        track = make_track(1, title="Gold Rush", artist="Neon Priest")  # no duration
        raw_match = _make_raw_match(
            match_method="isrc",
            title="Gold Rush",
            artist="Neon Priest",
            duration_ms=None,
        )

        result = self.service.evaluate_single_match(track, raw_match, "musicbrainz")

        assert result.success is False
        assert result.review_required is True
        assert result.evidence is not None
        assert result.evidence.duration_missing is True
        # The track was NOT updated with the connector id (not accepted).
        assert "musicbrainz" not in result.track.connector_track_identifiers

    def test_isrc_match_with_duration_but_missing_titles_auto_accepts(self):
        """Missing title/artist alone doesn't gate — the suspect check ran.

        With durations on both sides the ISRC reliability check is reachable,
        so neutral-missing text metadata may still auto-accept.
        """
        track = make_track(
            1, title="Gold Rush", artist="Neon Priest", duration_ms=200_000
        )
        raw_match = _make_raw_match(
            match_method="isrc", title="", artist="", duration_ms=200_000
        )

        result = self.service.evaluate_single_match(track, raw_match, "musicbrainz")

        assert result.success is True
        assert result.review_required is False
        assert result.evidence is not None
        assert result.evidence.duration_missing is False
        assert result.evidence.isrc_suspect is False

    def test_artist_title_match_without_duration_is_not_gated(self):
        """The no-duration gate applies only to ISRC-grade methods."""
        track = make_track(1, title="Gold Rush", artist="Neon Priest")
        raw_match = _make_raw_match(
            match_method="artist_title",
            title="Gold Rush",
            artist="Neon Priest",
            duration_ms=None,
        )

        result = self.service.evaluate_single_match(track, raw_match, "spotify")

        assert result.success is True
        assert result.review_required is False


class TestTitleGate:
    """A name search returns the artist's songs, so the title has to agree.

    Artist and length agree in every case here, which is the evidence that
    outweighs a wrong title in the score.
    """

    def _zone(self, title: str, service_title: str, method: str = "artist_title"):
        return (
            MatchEvaluationService(config=config)
            .evaluate_single_match(
                make_track(1, title=title, artist="Radiohead", duration_ms=240_000),
                _make_raw_match(
                    match_method=method, title=service_title, artist="Radiohead"
                ),
                "spotify",
            )
            .zone
        )

    @pytest.mark.parametrize(
        ("title", "service_title"),
        [
            pytest.param("Creep", "Karma Police", id="other_song"),
            pytest.param("Lucky", "Let Down", id="other_short_song"),
            pytest.param("Intro", "Outro", id="similarity_equal_to_a_variation"),
            pytest.param(
                "Creep - 2009 Remaster",
                "Karma Police - 2009 Remaster",
                id="shared_remaster_suffix",
            ),
            pytest.param(
                "Creep - Live at Reading 1994",
                "Karma Police - Live at Reading 1994",
                id="shared_live_suffix",
            ),
            pytest.param(
                "Lucky (feat. JAY-Z)", "Umbrella (feat. JAY-Z)", id="shared_guest"
            ),
            pytest.param(
                "Lucky feat. JAY-Z", "Umbrella feat. JAY-Z", id="shared_bare_guest"
            ),
            pytest.param("(Nice Dream)", "Karma Police (Live)", id="all_in_brackets"),
            pytest.param("\u3055\u304f\u3089", "\u591c\u7a7a", id="other_kana_song"),
            pytest.param("!!!", "Creep", id="symbols_against_words"),
        ],
    )
    def test_another_song_by_the_artist_is_refused(self, title, service_title):
        assert self._zone(title, service_title) == "reject"
        assert self._zone(service_title, title) == "reject"

    @pytest.mark.parametrize(
        ("title", "service_title"),
        [
            pytest.param("Creep", "Creep - 2009 Remaster", id="remaster"),
            pytest.param("Creep", "Creep (Live at Glastonbury)", id="live"),
            pytest.param("Creep", "Creep Live", id="live_without_separator"),
            pytest.param(
                "Creep - 2008 Remaster",
                "Creep (Live at Glastonbury)",
                id="different_suffixes",
            ),
            pytest.param(
                "Umbrella ft. JAY-Z", "Umbrella (Radio Edit)", id="guest_and_edit"
            ),
            pytest.param("Umbrella", "Umbrella (feat. JAY-Z)", id="guest"),
            pytest.param("Weird Fishes", "Weird Fishes / Arpeggi", id="medley_part"),
            pytest.param(
                "Weird Fishes/Arpeggi", "Weird Fishes / Arpeggi", id="slash_spacing"
            ),
            pytest.param("Twenty-One", "TWENTY ONE", id="hyphen_and_case"),
            pytest.param("Don't Stop", "Dont Stop", id="apostrophe"),
            pytest.param("D\u00e9j\u00e0 Vu", "Deja Vu", id="accents"),
            pytest.param("(Nice Dream)", "Nice Dream", id="all_in_brackets"),
            pytest.param("Untitled #1 (Vaka)", "Vaka", id="other_name_in_brackets"),
            pytest.param("Colour", "Color", id="phonetic"),
            pytest.param("4 Minutes", "Four Minutes", id="moderately_alike"),
            pytest.param("\u2605", "\u2605", id="symbol_only"),
            pytest.param(
                "\u3055\u304f\u3089",
                "\u3055\u304f\u3089 - 2012 Remaster",
                id="kana_remaster",
            ),
            pytest.param("Creep", "", id="no_service_title"),
        ],
    )
    def test_the_same_song_under_another_spelling_is_accepted(
        self, title, service_title
    ):
        assert self._zone(title, service_title) == "accept"

    def test_a_service_that_states_no_title_does_not_disagree(self):
        raw = _make_raw_match(match_method="artist_title", artist="Radiohead")
        del raw["service_data"]["title"]

        result = MatchEvaluationService(config=config).evaluate_single_match(
            make_track(1, title="Creep", artist="Radiohead", duration_ms=240_000),
            raw,
            "spotify",
        )

        assert result.zone == "accept"

    @pytest.mark.parametrize("method", ["isrc", "mbid"])
    def test_an_identifier_outranks_a_translated_title(self, method):
        assert self._zone("99 Luftballons", "Neunundneunzig", method) == "accept"


class TestEvaluateRawMatches:
    """Test batch evaluation with three-zone classification."""

    def setup_method(self) -> None:
        self.service = MatchEvaluationService(config=config)

    def test_each_track_lands_in_exactly_one_outcome(self):
        """Accepted, review, rejected and no-match are all returned.

        Rejections and no-matches feed the negative cache, so they are part
        of the result, not only the accepted matches.
        """
        tracks = [
            make_track(1, title="Good Match", artist="Artist", duration_ms=240_000),
            # Mid-batch, so an unmatched track cannot end the evaluation.
            make_track(4, title="Unmatched", artist="Artist", duration_ms=240_000),
            make_track(2, title="No Duration", artist="Artist"),
            make_track(3, title="Bad Match", artist="Artist", duration_ms=240_000),
        ]
        raw_matches = {
            1: _make_raw_match(
                connector_id="sp:1", title="Good Match", artist="Artist"
            ),
            # ISRC-grade with no duration on either side: a human confirms it.
            2: _make_raw_match(
                connector_id="sp:2",
                title="No Duration",
                artist="Artist",
                duration_ms=None,
            ),
            3: _make_raw_match(
                connector_id="sp:3",
                match_method="artist_title",
                title="Totally Different",
                artist="Wrong Artist",
                duration_ms=999_999,
            ),
        }

        result = self.service.evaluate_raw_matches(tracks, raw_matches, "spotify")

        assert list(result.accepted) == [1]
        assert result.accepted[1].connector_id == "sp:1"
        assert result.accepted[1].track.connector_track_identifiers == {
            "spotify": "sp:1"
        }
        assert list(result.review_candidates) == [2]
        assert result.review_candidates[2].connector_id == "sp:2"
        assert [r.connector_id for r in result.rejected] == ["sp:3"]
        assert result.no_match_track_ids == [4]
