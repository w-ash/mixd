"""Tests for ``tidal_connector_track``: one fetched Tidal track as a connector track.

Artists arrive on the detail, not the track value — Tidal serves them as
side-loaded relationship resources.
"""

from src.domain.entities import ConnectorArtistCredit
from src.infrastructure.connectors.tidal.conversions import tidal_connector_track
from src.infrastructure.connectors.tidal.models import TidalTrack, TidalTrackDetail


def _detail(
    isrc: str | None = "us-um7-23-09818",
    duration_seconds: int | None = 200,
    artist_names: tuple[str, ...] = ("Main Artist", "Featured Artist"),
    artist_ids: tuple[str, ...] = ("a1", "a2"),
    **album: str,
) -> TidalTrackDetail:
    return TidalTrackDetail(
        track=TidalTrack(
            id="12345", title="Test Song", isrc=isrc, duration_seconds=duration_seconds
        ),
        artist_names=artist_names,
        artist_ids=artist_ids,
        replacement_id=None,
        **album,
    )


class TestTidalConnectorTrack:
    def test_full_detail_maps_all_fields(self):
        record = tidal_connector_track(
            _detail(
                album_id="al1",
                album_title="Blue Lines",
                album_type="ALBUM",
                album_release_date="1991-04-08",
            )
        )

        assert record.connector_name == "tidal"
        assert record.connector_track_identifier == "12345"
        assert record.title == "Test Song"
        assert record.artists == (
            ConnectorArtistCredit("Main Artist", connector_artist_identifier="a1"),
            ConnectorArtistCredit("Featured Artist", connector_artist_identifier="a2"),
        )
        assert record.duration_ms == 200_000
        assert record.isrc == "USUM72309818"
        assert (record.album_identifier, record.album) == ("al1", "Blue Lines")
        # The key and the case that every service's album record has.
        assert record.album_metadata == {
            "album_type": "album",
            "release_date": "1991-04-08",
        }

    def test_ids_that_do_not_line_up_name_no_artist(self):
        record = tidal_connector_track(_detail(artist_ids=("a1",)))

        assert record.artists == (
            ConnectorArtistCredit("Main Artist"),
            ConnectorArtistCredit("Featured Artist"),
        )

    def test_what_tidal_does_not_state_is_unknown(self):
        record = tidal_connector_track(
            _detail(isrc="not-an-isrc", duration_seconds=None)
        )

        assert record.isrc is None
        assert record.duration_ms is None
        assert record.album is None
        assert record.album_metadata == {}
