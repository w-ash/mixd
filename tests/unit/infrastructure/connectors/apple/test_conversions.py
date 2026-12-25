"""Tests for ``apple_connector_track``: one Apple Music song as a connector track.

The album cases run on the redacted live captures.
"""

from src.domain.entities import ConnectorArtistCredit
from src.infrastructure.connectors.apple.conversions import apple_connector_track
from src.infrastructure.connectors.apple.models import (
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSongsResponse,
)
from tests.fixtures import make_apple_song
from tests.unit.infrastructure.connectors.apple.test_models import load_fixture


class TestAppleConnectorTrack:
    def test_full_song_maps_all_fields(self):
        record = apple_connector_track(
            make_apple_song(
                song_id="1613600188",
                name="Test Song",
                artist="Test Artist",
                album="Test Album",
                duration_ms=200_000,
                isrc="us-um7-23-09818",
            )
        )

        assert record.connector_name == "apple"
        assert record.connector_track_identifier == "1613600188"
        assert record.title == "Test Song"
        assert record.artists == (ConnectorArtistCredit(credited_name="Test Artist"),)
        assert record.album == "Test Album"
        assert record.duration_ms == 200_000
        assert record.isrc == "USUM72309818"

    def test_what_apple_does_not_state_is_unknown(self):
        record = apple_connector_track(
            make_apple_song(artist="", album="", duration_ms=0, isrc="not-an-isrc")
        )

        assert record.artists == ()
        assert record.album is None
        assert record.duration_ms is None
        assert record.isrc is None

    def test_the_record_stands_under_the_id_that_is_current(self):
        song = make_apple_song(song_id="old101", catalog_id="new202")

        assert apple_connector_track(song).connector_track_identifier == "new202"


class TestAppleAlbum:
    """The album edition and position, from the redacted live captures."""

    def test_catalog_song_states_its_album_and_position(self):
        response = AppleMusicSongsResponse.model_validate(
            load_fixture("songs_by_isrc_multi.json")
        )

        record = apple_connector_track(response.data[2])

        assert record.album_identifier == "1694567359"
        assert record.album == "CSD 2023"
        # A song names its own artist only.
        assert record.album_artists == ()
        assert (record.disc_number, record.track_number) == (1, 52)

    def test_song_without_relationships_keeps_its_position(self):
        """Recently-played songs carry no album relationship."""
        response = AppleMusicRecentlyPlayedResponse.model_validate(
            load_fixture("recently_played_page.json")
        )

        record = apple_connector_track(response.data[1])

        assert record.album_identifier is None
        assert record.album == "Always With Me"
        assert (record.disc_number, record.track_number) == (1, 7)

    def test_the_stored_dump_carries_no_placement(self):
        response = AppleMusicSongsResponse.model_validate(
            load_fixture("songs_by_isrc_hit.json")
        )

        dump = apple_connector_track(response.data[0]).raw_metadata

        assert dump.keys() == {"id", "type", "attributes"}
        assert dump["attributes"].keys().isdisjoint({"disc_number", "track_number"})
