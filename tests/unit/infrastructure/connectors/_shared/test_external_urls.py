"""Registry-declared connector links resolve by registry name."""

from src.infrastructure.connectors._shared.external_urls import (
    connector_artist_url,
    connector_track_url,
)


class TestConnectorTrackUrl:
    def test_declared_hook_builds_the_connectors_own_page(self):
        assert (
            connector_track_url("spotify", "4cOdK2wGLETKBW3PvgPWqT")
            == "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        )

    def test_connector_without_a_hook_yields_none(self):
        # Last.fm stores "artist::title" composites, which address no page.
        assert connector_track_url("lastfm", "aphex twin::xtal") is None

    def test_unknown_service_yields_none(self):
        assert connector_track_url("myspace", "123") is None


class TestConnectorArtistUrl:
    def test_declared_hook_builds_the_connectors_own_page(self):
        assert (
            connector_artist_url("spotify", "4tZwfgrHOc3mvqYlEYSvVi")
            == "https://open.spotify.com/artist/4tZwfgrHOc3mvqYlEYSvVi"
        )

    def test_lastfm_encodes_the_name_it_is_keyed_by(self):
        assert (
            connector_artist_url("lastfm", "Sigur Rós")
            == "https://www.last.fm/music/Sigur%20R%C3%B3s"
        )

    def test_unknown_service_and_blank_identifier_yield_none(self):
        assert connector_artist_url("myspace", "123") is None
        assert connector_artist_url("spotify", "  ") is None
