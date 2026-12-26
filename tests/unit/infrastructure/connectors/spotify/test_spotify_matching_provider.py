"""Tests for SpotifyProvider matching provider.

Tests ISRC matching, artist/title matching, raw match creation,
and ISRC-to-artist/title fallback behavior.
"""

from unittest.mock import AsyncMock, MagicMock, call

import pytest

from src.config import create_evaluation_service
from src.config.constants import SpotifyConstants
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ServiceUnavailableError,
)
from src.domain.matching.types import MatchFailureReason
from src.infrastructure.connectors.spotify.client import (
    field_filtered_search_query,
    free_text_search_query,
)
from src.infrastructure.connectors.spotify.matching_provider import SpotifyProvider
from src.infrastructure.connectors.spotify.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyExternalIds,
    SpotifyTrack,
)
from tests.fixtures.factories import make_spotify_track, make_track


def _make_provider() -> tuple[SpotifyProvider, AsyncMock]:
    """Create a SpotifyProvider with a mocked connector."""
    connector = AsyncMock()
    provider = SpotifyProvider(connector_instance=connector)
    return provider, connector


class TestSpotifyProviderMatchByISRC:
    """Test ISRC-based matching via Spotify API."""

    async def test_successful_isrc_search_returns_match(self):
        """Successful ISRC search should produce a match."""
        provider, connector = _make_provider()
        track = make_track(isrc="USRC11111111")
        spotify_result = make_spotify_track(spotify_id="sp_abc")
        connector.search_by_isrc.return_value = spotify_result

        matches, failures = await provider._match_by_isrc([track])

        assert track.id in matches
        assert matches[track.id]["connector_id"] == "sp_abc"
        assert matches[track.id]["match_method"] == "isrc"
        assert len(failures) == 0
        connector.search_by_isrc.assert_called_once_with("USRC11111111")

    async def test_no_results_returns_failure(self):
        """No Spotify results for ISRC should produce NO_RESULTS failure."""
        provider, connector = _make_provider()
        track = make_track(isrc="USRC00000000")
        connector.search_by_isrc.return_value = None

        matches, failures = await provider._match_by_isrc([track])

        assert len(matches) == 0
        assert len(failures) == 1
        assert failures[0].reason == MatchFailureReason.NO_RESULTS
        assert failures[0].track_id == track.id

    async def test_api_error_returns_failure(self):
        """API exception during ISRC search should produce API_ERROR failure."""
        provider, connector = _make_provider()
        track = make_track(isrc="USRC11111111")
        connector.search_by_isrc.side_effect = RuntimeError("Connection timeout")

        matches, failures = await provider._match_by_isrc([track])

        assert len(matches) == 0
        assert len(failures) == 1
        assert failures[0].reason == MatchFailureReason.API_ERROR
        assert failures[0].exception_type == "RuntimeError"

    async def test_a_refused_sign_in_ends_the_search(self):
        """Every other song would fail the same way until the user signs in."""
        provider, connector = _make_provider()
        refusal = ConnectorAuthRequiredError("spotify")
        connector.search_by_isrc.side_effect = refusal

        result = await provider.fetch_raw_matches_for_tracks([
            make_track(isrc="US0000"),
            make_track(isrc="US0001"),
        ])

        assert result.refusal is refusal
        assert connector.search_by_isrc.await_count == 1
        connector.search_track.assert_not_awaited()

    async def test_track_without_isrc_routed_to_artist_title(self):
        """A track lacking ISRC is routed to artist/title matching, not rejected.

        Validation is the base partition's job (the single validation point), so
        a no-ISRC track never reaches the ISRC path: it falls to artist/title.
        """
        provider, connector = _make_provider()
        track = make_track(title="Song", artist="Artist", isrc=None)
        connector.search_track.return_value = [
            make_spotify_track(spotify_id="sp_at", name="Song")
        ]

        result = await provider.fetch_raw_matches_for_tracks([track])

        assert track.id in result.matches
        assert result.matches[track.id]["match_method"] == "artist_title"
        connector.search_by_isrc.assert_not_called()


class TestSpotifyProviderMatchByArtistTitle:
    """Test artist/title-based matching via Spotify API."""

    async def test_successful_search_picks_best_candidate(self):
        """Should pick the candidate with highest title similarity."""
        provider, connector = _make_provider()
        track = make_track(title="Karma Police", artist="Radiohead")

        # Return two candidates — exact match and a partial match
        exact = make_spotify_track(
            spotify_id="sp_exact", name="Karma Police", artist_name="Radiohead"
        )
        partial = make_spotify_track(
            spotify_id="sp_partial", name="Karma Police - Live", artist_name="Radiohead"
        )
        connector.search_track.return_value = [partial, exact]

        matches, failures = await provider._match_by_artist_title([track])

        assert track.id in matches
        assert matches[track.id]["connector_id"] == "sp_exact"
        assert matches[track.id]["match_method"] == "artist_title"

    async def test_api_error_handled_gracefully(self):
        """API exception during search should produce API_ERROR failure."""
        provider, connector = _make_provider()
        track = make_track()
        connector.search_track.side_effect = RuntimeError("Rate limited")

        matches, failures = await provider._match_by_artist_title([track])

        assert len(matches) == 0
        assert len(failures) == 1
        assert failures[0].reason == MatchFailureReason.API_ERROR


class TestSpotifyProviderSearchWidening:
    """The quoted filter is precise; one free-text retry buys back its recall.

    'Creep (Acoustic Version)' against Spotify's stored 'Creep - Acoustic'
    filters the track out entirely, which the loose pre-quoting query used to
    match. The retry is bounded to the zero-candidate case.
    """

    TITLE = "Creep (Acoustic Version)"

    async def test_zero_filtered_candidates_trigger_one_free_text_retry(self):
        provider, connector = _make_provider()
        track = make_track(title=self.TITLE, artist="Radiohead")
        widened_hit = make_spotify_track(
            spotify_id="sp_acoustic", name="Creep - Acoustic"
        )
        connector.search_track.side_effect = [[], [widened_hit]]

        matches, failures = await provider._match_by_artist_title([track])

        assert connector.search_track.await_args_list == [
            call(
                field_filtered_search_query("Radiohead", self.TITLE),
                SpotifyConstants.SEARCH_DEFAULT_LIMIT,
            ),
            call(
                free_text_search_query("Radiohead", self.TITLE),
                SpotifyConstants.SEARCH_DEFAULT_LIMIT,
            ),
        ]
        # The widened candidates flow into the provider's normal evaluation.
        assert len(failures) == 0
        assert matches[track.id]["connector_id"] == "sp_acoustic"

    async def test_a_filtered_hit_never_widens(self):
        provider, connector = _make_provider()
        track = make_track(title="Creep", artist="Radiohead")
        connector.search_track.return_value = [
            make_spotify_track(spotify_id="sp_exact", name="Creep")
        ]

        _ = await provider._match_by_artist_title([track])

        connector.search_track.assert_called_once_with(
            field_filtered_search_query("Radiohead", "Creep"),
            SpotifyConstants.SEARCH_DEFAULT_LIMIT,
        )

    async def test_a_refused_filter_still_asks_by_free_text(self):
        """The filtered query is the longer one, and Spotify limits the length."""
        provider, connector = _make_provider()
        track = make_track(title=self.TITLE, artist="Radiohead")
        connector.search_track.side_effect = [
            ServiceUnavailableError("400"),
            [make_spotify_track(spotify_id="sp_acoustic", name="Creep - Acoustic")],
        ]

        result = await provider.fetch_raw_matches_for_tracks([track])

        assert result.matches[track.id]["connector_id"] == "sp_acoustic"

    @pytest.mark.parametrize("refused", [0, 1])
    async def test_one_refused_query_is_no_miss(self, refused: int):
        provider, connector = _make_provider()
        track = make_track(title=self.TITLE, artist="Radiohead")
        answers: list[object] = [[], []]
        answers[refused] = ServiceUnavailableError("Spotify is down")
        connector.search_track.side_effect = answers

        result = await provider.fetch_raw_matches_for_tracks([track])

        assert result.unanswered == {track.id: "Spotify is down"}

    async def test_both_passes_empty_is_still_one_failure(self):
        provider, connector = _make_provider()
        track = make_track(title="Obscure Song", artist="Unknown Artist")
        connector.search_track.return_value = []

        matches, failures = await provider._match_by_artist_title([track])

        assert len(matches) == 0
        assert [f.reason for f in failures] == [MatchFailureReason.NO_RESULTS]
        assert failures[0].track_id == track.id
        assert connector.search_track.await_count == 2


class TestSpotifyProviderCreateRawMatch:
    """Test raw match creation from Spotify API response data."""

    def test_extracts_correct_fields(self):
        """Should extract all relevant fields from SpotifyTrack model."""
        provider, _ = _make_provider()
        spotify_track = SpotifyTrack(
            id="sp_123",
            name="Test Song",
            artists=[SpotifyArtist(name="Artist 1"), SpotifyArtist(name="Artist 2")],
            duration_ms=240_000,
            album=SpotifyAlbum(id="alb1", name="Test Album", release_date="2024-01-01"),
            external_ids=SpotifyExternalIds(isrc="USRC11111111"),
        )

        result = provider._create_raw_match(spotify_track, "isrc")

        assert result is not None
        assert result["connector_id"] == "sp_123"
        assert result["match_method"] == "isrc"
        assert result["service_data"]["title"] == "Test Song"
        assert result["service_data"]["artist"] == "Artist 1"
        assert result["service_data"]["artists"] == ["Artist 1", "Artist 2"]
        assert result["service_data"]["duration_ms"] == 240_000
        assert result["service_data"]["album"] == "Test Album"
        assert result["service_data"]["isrc"] == "USRC11111111"
        assert result["album"].album_identifier == "alb1"

    def test_handles_missing_optional_fields(self):
        """Should handle missing optional fields gracefully."""
        provider, _ = _make_provider()
        spotify_track = SpotifyTrack(
            id="sp_minimal",
            name="Minimal Track",
            artists=[],
            duration_ms=0,
        )

        result = provider._create_raw_match(spotify_track, "artist_title")

        assert result is not None
        assert result["connector_id"] == "sp_minimal"
        assert result["service_data"] == {
            "title": "Minimal Track",
            "artist": "",
            "album": None,
            "artists": [],
            "duration_ms": 0,
            "release_date": None,
            "isrc": None,
        }

    def test_returns_none_on_exception(self):
        """Should return None if data extraction fails."""
        provider, _ = _make_provider()
        # A model without its fields raises where one is read.
        bad_model = MagicMock(spec=[])

        result = provider._create_raw_match(bad_model, "isrc")

        assert result is None


class TestSpotifyProviderISRCFallback:
    """Tracks whose ISRC search misses fall back to artist/title matching."""

    async def test_successful_isrc_tracks_not_retried(self):
        """Tracks that succeed via ISRC should NOT be sent to artist/title."""
        provider, connector = _make_provider()

        track = make_track(title="Song", artist="Artist", isrc="USRC11111111")

        # ISRC search succeeds
        spotify_result = make_spotify_track(spotify_id="sp_isrc")
        connector.search_by_isrc.return_value = spotify_result

        result = await provider.fetch_raw_matches_for_tracks([track])

        assert len(result.matches) == 1
        assert result.matches[track.id]["match_method"] == "isrc"
        connector.search_track.assert_not_called()

    async def test_mixed_isrc_and_non_isrc_tracks(self):
        """Mixed batch: ISRC success + ISRC failure (fallback) + non-ISRC."""
        provider, connector = _make_provider()

        track_isrc_success = make_track(title="A", artist="X", isrc="ISRC_OK")
        track_isrc_fail = make_track(title="B", artist="Y", isrc="ISRC_FAIL")
        track_no_isrc = make_track(title="C", artist="Z")

        # ISRC: track 1 succeeds, track 2 fails
        async def isrc_side_effect(isrc: str):
            if isrc == "ISRC_OK":
                return make_spotify_track(spotify_id="sp_1")
            return None

        connector.search_by_isrc.side_effect = isrc_side_effect

        # Artist/title: tracks 2 and 3 succeed
        async def search_side_effect(query: str, limit: int):
            title = query.split('track:"')[1].rstrip('"')
            return [make_spotify_track(spotify_id=f"sp_{title}", name=title)]

        connector.search_track.side_effect = search_side_effect

        result = await provider.fetch_raw_matches_for_tracks([
            track_isrc_success,
            track_isrc_fail,
            track_no_isrc,
        ])

        assert len(result.matches) == 3
        assert result.matches[track_isrc_success.id]["match_method"] == "isrc"
        assert result.matches[track_isrc_fail.id]["match_method"] == "artist_title"
        assert result.matches[track_no_isrc.id]["match_method"] == "artist_title"


class TestSearchThatFindsOnlyAnotherSong:
    async def test_the_wrong_song_is_not_accepted(self):
        """The filtered query misses and the widened one finds the artist only."""
        provider, connector = _make_provider()
        track = make_track(title="Creep", artist="Radiohead", duration_ms=238_000)
        other_song = make_spotify_track(
            "sp_karma", "Karma Police", "Radiohead", duration_ms=238_000
        )
        connector.search_track.side_effect = [[], [other_song]]

        result = await provider.fetch_raw_matches_for_tracks([track])
        evaluation = create_evaluation_service().evaluate_raw_matches(
            [track], result.matches, "spotify"
        )

        assert evaluation.accepted == {}
        assert evaluation.review_candidates == {}
        assert [match.connector_id for match in evaluation.rejected] == ["sp_karma"]
