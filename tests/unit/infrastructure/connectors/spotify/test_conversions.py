"""Tests for Spotify track conversion — ``convert_spotify_track_to_connector``.

Pins the credits: each carries the Spotify artist id on itself (``None``
where Spotify sent none), and the ``raw_metadata`` shape stays the full model
dump plus ``album_id`` and ``explicit``. Pins the album id and the position
that the track carries as typed fields.
"""

from typing import ClassVar

import pytest

from src.infrastructure.connectors.spotify.conversions import (
    convert_spotify_track_to_connector,
)
from src.infrastructure.connectors.spotify.models import SpotifyAlbum, SpotifyArtist
from tests.fixtures import make_spotify_track


def _credits(ct) -> list[tuple[str, str | None]]:
    return [(a.credited_name, a.connector_artist_identifier) for a in ct.artists]


class TestArtistCredits:
    def test_each_credit_carries_its_artist_id(self):
        track = make_spotify_track(
            "sp1",
            "Song",
            artists=[
                SpotifyArtist(id="a1", name="Alpha"),
                SpotifyArtist(id="a2", name="Beta"),
            ],
        )

        ct = convert_spotify_track_to_connector(track)

        assert _credits(ct) == [("Alpha", "a1"), ("Beta", "a2")]

    def test_missing_id_is_none_on_that_credit(self):
        track = make_spotify_track(
            "sp1",
            "Song",
            artists=[SpotifyArtist(name="NoId"), SpotifyArtist(id="a2", name="Beta")],
        )

        ct = convert_spotify_track_to_connector(track)

        assert _credits(ct) == [("NoId", None), ("Beta", "a2")]

    def test_every_artist_keeps_its_credit_and_id(self):
        track = make_spotify_track(
            "sp1",
            "Song",
            artists=[SpotifyArtist(id="ghost"), SpotifyArtist(id="a2", name="Beta")],
        )

        ct = convert_spotify_track_to_connector(track)

        assert _credits(ct) == [("", "ghost"), ("Beta", "a2")]

    def test_no_artist_ids_ride_in_the_raw_metadata(self):
        ct = convert_spotify_track_to_connector(make_spotify_track("sp1", "Song"))
        assert "artist_ids" not in ct.raw_metadata


class TestRawMetadataShape:
    def test_carries_full_dump_with_album_id_and_explicit(self):
        track = make_spotify_track(
            "sp1", "Song", album=SpotifyAlbum(id="alb1", name="Album"), explicit=True
        )

        ct = convert_spotify_track_to_connector(track)

        assert ct.raw_metadata["album_id"] == "alb1"
        assert ct.raw_metadata["explicit"] is True
        assert ct.raw_metadata["id"] == "sp1"
        assert ct.raw_metadata["name"] == "Song"

    def test_album_id_is_none_without_album(self):
        track = make_spotify_track("sp1", "Song", album=None)

        ct = convert_spotify_track_to_connector(track)

        assert ct.raw_metadata["album_id"] is None


class TestAlbumPlacement:
    """The album id and position are typed on the track, from the raw payload."""

    PAYLOAD: ClassVar[dict[str, object]] = {
        "id": "sp1",
        "name": "Electioneering",
        "artists": [{"id": "a1", "name": "Radiohead"}],
        "album": {"id": "alb1", "name": "OK Computer"},
        "disc_number": 2,
        "track_number": 8,
    }

    def test_album_id_and_position_come_from_the_payload(self):
        ct = convert_spotify_track_to_connector(self.PAYLOAD)

        assert ct.album == "OK Computer"
        assert ct.album_identifier == "alb1"
        assert (ct.disc_number, ct.track_number) == (2, 8)

    @pytest.mark.parametrize("album", [None, {"id": None, "name": "Local"}])
    def test_no_album_id_reads_as_none(self, album):
        ct = convert_spotify_track_to_connector({**self.PAYLOAD, "album": album})

        assert ct.album_identifier is None

    def test_position_stays_out_of_the_stored_dump(self):
        ct = convert_spotify_track_to_connector(self.PAYLOAD)

        assert ct.raw_metadata.keys().isdisjoint({"disc_number", "track_number"})
