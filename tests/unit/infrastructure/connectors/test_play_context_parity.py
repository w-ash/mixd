"""Characterization: domain play-context builders match the resolver builders.

The projection (v0.10.0) rebuilds canonical play context from the ledger via
``src.domain.matching.play_projection.build_play_context`` — a byte-identical
port of the resolvers' ``_build_context``. The persisted key set is
user-visible data; this test pins the two implementations together so a drift
in either shows up as a failure, not as silent context divergence between
imported and rebuilt plays.

Only Spotify still has a second implementation: its context carries a per-run
``resolution_method``. Apple and Last.fm build theirs through the shared
resolution loop, which calls the domain builder directly, so there is nothing
left to drift.

Known, deliberate deviation: the spotify resolver stamps a per-run
``resolution_method`` (redirect/fallback) that is not reconstructible from
the ledger — the domain builder always records the stable resolver marker,
which equals the resolver's default for IDs it did not specially resolve.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from src.domain.entities import ConnectorTrackPlay
from src.domain.matching.play_projection import build_play_context
from src.infrastructure.connectors.spotify.play_resolver import (
    SpotifyConnectorPlayResolver,
)
from tests.fixtures import TEST_USER_ID, make_connector_play

_PLAYED_AT = datetime(2024, 11, 5, 9, 15, 0, tzinfo=UTC)


class TestSpotifyContextParity:
    def test_domain_builder_matches_resolver_builder(self):
        track_uri = "spotify:track:4iV5W9uYEdYUVa79Axb7Rh"
        play = make_connector_play(
            service="spotify",
            artist_name="Carwash",
            track_name="Striptease",
            album_name="Shimmer",
            played_at=_PLAYED_AT,
            ms_played=201_000,
            service_metadata={
                "track_uri": track_uri,
                "platform": "ios",
                "country": "US",
                "reason_start": "clickrow",
                "reason_end": "trackdone",
                "shuffle": True,
                "skipped": False,
                "offline": False,
                "incognito_mode": False,
                "extra_field": "passes through",
            },
            import_source="spotify_export",
            user_id=TEST_USER_ID,
        )
        resolver = SpotifyConnectorPlayResolver(spotify_connector=MagicMock())
        spotify_id = track_uri.rsplit(":", 1)[-1]

        assert build_play_context(play) == resolver._build_context(play, spotify_id)


class TestSpotifyApiContextParity:
    """The API channel resolves through the SAME resolver as the export channel.

    That reuse is v0.10.0's zero-new-dedup-code claim; this pins that its
    context comes out channel-shaped rather than export-shaped.
    """

    @staticmethod
    def _api_play() -> ConnectorTrackPlay:
        return make_connector_play(
            service="spotify",
            artist_name="Carwash",
            track_name="Striptease",
            album_name="Shimmer",
            played_at=_PLAYED_AT,
            ms_played=None,
            service_metadata={
                "track_uri": "spotify:track:4iV5W9uYEdYUVa79Axb7Rh",
                "duration_ms": 201_000,
                "context_type": "playlist",
                "context_uri": "spotify:playlist:37i9dQZF1DX0XUsuxWHRQd",
                "extra_field": "passes through",
            },
            import_source="spotify_api",
            user_id=TEST_USER_ID,
        )

    def test_domain_builder_matches_resolver_builder(self):
        play = self._api_play()
        resolver = SpotifyConnectorPlayResolver(spotify_connector=MagicMock())
        spotify_id = "4iV5W9uYEdYUVa79Axb7Rh"

        assert build_play_context(play) == resolver._build_context(play, spotify_id)

    def test_export_only_behavioral_keys_are_absent(self):
        """The API never observes these, so a null for each would be a lie."""
        context = build_play_context(self._api_play())

        for absent in (
            "platform",
            "country",
            "reason_start",
            "reason_end",
            "shuffle",
            "skipped",
            "offline",
            "incognito_mode",
        ):
            assert absent not in context, f"{absent} is export-only"

    def test_channel_native_keys_present_and_id_derived(self):
        context = build_play_context(self._api_play())

        assert context["spotify_track_id"] == "4iV5W9uYEdYUVa79Axb7Rh"
        assert context["context_type"] == "playlist"
        assert context["duration_ms"] == 201_000
        assert context["extra_field"] == "passes through"
