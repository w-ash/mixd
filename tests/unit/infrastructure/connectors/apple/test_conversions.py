"""Tests for ``apple_connector_track``: one Apple Music song as a connector track.

The album cases run on the redacted live captures.
"""

import pytest

from src.domain.entities import ConnectorArtistCredit
from src.domain.entities.album_facts import AlbumCover
from src.domain.matching.album_enrichment import TrackPosition
from src.infrastructure.connectors.apple.conversions import (
    apple_album_payload,
    apple_connector_track,
)
from src.infrastructure.connectors.apple.models import (
    AppleMusicAlbum,
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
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


def _artists(*named: tuple[str, str | None]) -> dict[str, object]:
    return {
        "artists": {
            "data": [
                {"id": identifier, "attributes": name and {"name": name}}
                for identifier, name in named
            ]
        }
    }


def _album(**attributes: object) -> AppleMusicAlbum:
    return AppleMusicAlbum.model_validate({
        "id": "a1",
        "attributes": {"name": "Swim", "isSingle": False, "isCompilation": False}
        | attributes,
    })


@pytest.mark.parametrize(
    ("credit", "artists", "expected"),
    [
        pytest.param("Caribou", [("1", "Caribou")], "1", id="the same name"),
        pytest.param("CARIBOU ", [("1", "Caribou")], "1", id="another case"),
        pytest.param("Caribou", [("2", "Daphni"), ("1", "Caribou")], "1", id="second"),
        pytest.param("A & B", [("1", "A"), ("2", "B")], None, id="two names in one"),
        pytest.param("A & B", [("1", "A")], None, id="only the first is linked"),
        pytest.param("Nirvana", [("1", "Nirvana"), ("2", "Nirvana")], None, id="twins"),
        pytest.param("Caribou", [("1", None)], None, id="an id without its name"),
        pytest.param("The The", [("1", "The")], None, id="nearly the same"),
        pytest.param("Caribou", [], None, id="no artist"),
    ],
)
def test_an_artist_id_counts_only_for_the_same_name(
    credit: str, artists: list[tuple[str, str | None]], expected: str | None
):
    song = AppleMusicSong.model_validate({
        "id": "s1",
        "attributes": {"name": "Sun", "artistName": credit},
        "relationships": _artists(*artists),
    })
    album = AppleMusicAlbum.model_validate({
        "id": "a1",
        "attributes": {"name": "Swim", "artistName": credit},
        "relationships": _artists(*artists),
    })

    stated = (ConnectorArtistCredit(credit, expected),)
    assert apple_connector_track(song).artists == stated
    assert apple_album_payload(album).record.artists == stated


class TestAppleAlbumPayload:
    @pytest.mark.parametrize(
        ("attributes", "expected"),
        [
            pytest.param({}, "album", id="an album"),
            pytest.param({"name": "Swim - EP"}, "ep", id="an EP"),
            pytest.param({"name": "Swim - Single"}, "single", id="a single of two"),
            pytest.param({"isSingle": True}, "single", id="one song"),
            pytest.param(
                {"name": "Swim - EP", "isSingle": True}, "ep", id="the title first"
            ),
            pytest.param({"isCompilation": True}, "compilation", id="a compilation"),
            pytest.param({"isSingle": None}, None, id="nothing stated"),
        ],
    )
    def test_the_format(self, attributes: dict[str, object], expected: str | None):
        assert apple_album_payload(_album(**attributes)).record.format == expected

    @pytest.mark.parametrize(
        ("artwork", "expected"),
        [
            ({"url": "https://i/{w}x{h}bb.jpg", "width": 3000}, [300, 640]),
            ({"url": "https://i/{w}x{h}bb.jpg", "width": 500}, [300, 500]),
            ({"url": "https://i/{w}x{h}bb.jpg", "width": 200}, [200]),
            ({"url": "", "width": 3000}, []),
            (None, []),
        ],
        ids=["large", "medium", "small", "no address", "none"],
    )
    def test_no_cover_is_larger_than_apple_has_it(
        self, artwork: dict[str, object] | None, expected: list[int]
    ):
        covers = apple_album_payload(_album(artwork=artwork)).record.covers

        assert covers == tuple(
            AlbumCover(f"https://i/{width}x{width}bb.jpg", width) for width in expected
        )

    def test_a_video_has_no_place_among_the_songs(self):
        album = AppleMusicAlbum.model_validate({
            "id": "a1",
            "relationships": {
                "tracks": {
                    "data": [
                        {
                            "id": identifier,
                            "type": kind,
                            "attributes": {"discNumber": 1, "trackNumber": number},
                        }
                        for identifier, kind, number in (
                            ("s1", "songs", 1),
                            ("v1", "music-videos", 2),
                            ("s2", "songs", None),
                        )
                    ]
                }
            },
        })

        assert apple_album_payload(album).positions == (TrackPosition("s1", 1, 1),)
