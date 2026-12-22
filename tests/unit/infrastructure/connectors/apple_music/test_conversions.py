"""Tests for Apple Music → domain conversions.

Validates ``create_track_from_apple_song``: field mapping, ISRC
normalization, missing-optionals handling, and required-field refusal.

Fixtures are PROVISIONAL pending the live-probe packet.
"""

import pytest

from src.domain.entities import ConnectorAlbumPlacement
from src.infrastructure.connectors.apple_music.conversions import (
    apple_album_placement,
    create_track_from_apple_song,
)
from src.infrastructure.connectors.apple_music.models import (
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSongsResponse,
)
from tests.fixtures import make_apple_song
from tests.unit.infrastructure.connectors.apple_music.test_models import load_fixture


class TestCreateTrackFromAppleSong:
    def test_full_song_maps_all_fields(self):
        song = make_apple_song(
            song_id="1613600188",
            name="Test Song",
            artist="Test Artist",
            album="Test Album",
            duration_ms=200_000,
            isrc="USUM72309818",
        )

        track = create_track_from_apple_song("1613600188", song, user_id="u1")

        assert track.title == "Test Song"
        assert [a.credited_name for a in track.artists] == ["Test Artist"]
        assert track.album == "Test Album"
        assert track.duration_ms == 200_000
        assert track.isrc == "USUM72309818"
        assert track.user_id == "u1"
        assert track.connector_track_identifiers["apple"] == "1613600188"

    def test_isrc_is_normalized(self):
        song = make_apple_song(isrc="us-um7-23-09818")
        track = create_track_from_apple_song(song.id, song, user_id="u1")
        assert track.isrc == "USUM72309818"

    def test_invalid_isrc_becomes_none(self):
        song = make_apple_song(isrc="not-an-isrc")
        track = create_track_from_apple_song(song.id, song, user_id="u1")
        assert track.isrc is None

    def test_missing_optionals_handled(self):
        song = make_apple_song(album="", duration_ms=0, isrc=None, release_date=None)
        track = create_track_from_apple_song(song.id, song, user_id="u1")
        assert track.album is None
        assert track.duration_ms is None
        assert track.isrc is None

    def test_missing_title_raises(self):
        song = make_apple_song()
        song.attributes.name = ""
        with pytest.raises(ValueError, match="title"):
            create_track_from_apple_song(song.id, song, user_id="u1")

    def test_missing_artist_raises(self):
        song = make_apple_song(artist="")
        with pytest.raises(ValueError, match="artist"):
            create_track_from_apple_song(song.id, song, user_id="u1")

    def test_track_keyed_on_given_id_not_song_id(self):
        """The caller passes the *current* id (catalogId on divergence)."""
        song = make_apple_song(song_id="old101", catalog_id="new202")
        track = create_track_from_apple_song("new202", song, user_id="u1")
        assert track.connector_track_identifiers["apple"] == "new202"


class TestAppleAlbumPlacement:
    """The album edition and position, from the redacted live captures."""

    def test_catalog_song_states_its_album_and_position(self):
        response = AppleMusicSongsResponse.model_validate(
            load_fixture("songs_by_isrc_multi.json")
        )

        assert apple_album_placement(response.data[2]) == ConnectorAlbumPlacement(
            album_identifier="1694567359",
            title="CSD 2023",
            artists=(),
            raw_metadata={},
            disc_number=1,
            track_number=52,
        )

    def test_song_without_relationships_keeps_its_position(self):
        """Recently-played songs carry no album relationship."""
        response = AppleMusicRecentlyPlayedResponse.model_validate(
            load_fixture("recently_played_page.json")
        )

        assert apple_album_placement(response.data[1]) == ConnectorAlbumPlacement(
            album_identifier=None,
            title="Always With Me",
            artists=(),
            raw_metadata={},
            disc_number=1,
            track_number=7,
        )

    def test_the_stored_dump_carries_no_placement(self):
        response = AppleMusicSongsResponse.model_validate(
            load_fixture("songs_by_isrc_hit.json")
        )

        dump = response.data[0].model_dump()

        assert dump.keys() == {"id", "type", "attributes"}
        assert dump["attributes"].keys().isdisjoint({"disc_number", "track_number"})
