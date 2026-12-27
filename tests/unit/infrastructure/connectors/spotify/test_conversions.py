"""Tests for Spotify track conversion — ``convert_spotify_track_to_connector``.

Pins the credits: each carries the Spotify artist id on itself (``None``
where Spotify sent none), and the ``raw_metadata`` is the full model dump. Pins the album id, the album's own
credits and the position that the track carries as typed fields, from the raw
payload and from the stored dump.
"""

from typing import ClassVar

import pytest

from src.domain.entities import ConnectorArtistCredit
from src.domain.entities.album_facts import AlbumCover, AlbumFacts
from src.domain.matching.album_enrichment import TrackPosition
from src.infrastructure.connectors.spotify.conversions import (
    convert_spotify_playlist_to_connector,
    convert_spotify_track_to_connector,
    spotify_album_payload,
    spotify_playlist_track_dump,
)
from src.infrastructure.connectors.spotify.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyExternalIds,
    SpotifyFullAlbum,
    SpotifyTrack,
)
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

    def test_an_artist_without_a_name_is_no_credit(self):
        track = make_spotify_track(
            "sp1",
            "Song",
            artists=[SpotifyArtist(id="ghost"), SpotifyArtist(id="a2", name="Beta")],
        )

        ct = convert_spotify_track_to_connector(track)

        assert _credits(ct) == [("Beta", "a2")]

    def test_no_artist_ids_ride_in_the_raw_metadata(self):
        ct = convert_spotify_track_to_connector(make_spotify_track("sp1", "Song"))
        assert "artist_ids" not in ct.raw_metadata


class TestSongFacts:
    @pytest.mark.parametrize(
        ("raw", "stored"),
        [("us-rc1-23-45678", "USRC12345678"), ("NOT AN ISRC", None), (None, None)],
    )
    def test_the_isrc_is_normalized_or_unknown(
        self, raw: str | None, stored: str | None
    ):
        """A raw ISRC would miss the key that songs are found by."""
        track = make_spotify_track(
            "sp1", "Song", external_ids=SpotifyExternalIds(isrc=raw)
        )

        assert convert_spotify_track_to_connector(track).isrc == stored

    def test_a_length_of_zero_is_unknown(self):
        track = make_spotify_track("sp1", "Song", duration_ms=0)

        assert convert_spotify_track_to_connector(track).duration_ms is None

    def test_the_stored_dump_is_the_whole_track(self):
        track = make_spotify_track(
            "sp1", "Song", album=SpotifyAlbum(id="alb1", name="Album"), explicit=True
        )

        dump = convert_spotify_track_to_connector(track).raw_metadata

        assert dump["id"] == "sp1"
        assert dump["name"] == "Song"
        assert dump["explicit"] is True
        assert dump["album"]["id"] == "alb1"


class TestAlbumPlacement:
    """The album id and position are typed on the track, from the raw payload."""

    COVER: ClassVar[dict[str, object]] = {
        "url": "https://i.scdn.co/image/cover",
        "height": 640,
        "width": 640,
    }
    PAYLOAD: ClassVar[dict[str, object]] = {
        "id": "sp1",
        "name": "Electioneering",
        "artists": [{"id": "a1", "name": "Radiohead"}],
        "album": {
            "id": "alb1",
            "name": "OK Computer",
            "album_type": "album",
            "artists": [{"id": "a1", "name": "Radiohead"}],
        },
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

    def test_the_playlist_dump_rebuilds_the_same_album_facts(self):
        """A playlist item stores the dump, and its import converts that dump."""
        payload = {
            **self.PAYLOAD,
            "album": {**self.PAYLOAD["album"], "images": [self.COVER]},
        }
        dump = spotify_playlist_track_dump(SpotifyTrack.model_validate(payload))

        ct = convert_spotify_track_to_connector(dump)

        assert (ct.album_identifier, ct.disc_number, ct.track_number) == ("alb1", 2, 8)
        assert ct.album_artists == (
            ConnectorArtistCredit(
                credited_name="Radiohead", connector_artist_identifier="a1"
            ),
        )
        assert ct.album_facts.covers == (
            AlbumCover("https://i.scdn.co/image/cover", 640),
        )

    def test_the_cover_goes_to_the_album_record_and_not_to_the_tracks_payload(self):
        payload = {
            **self.PAYLOAD,
            "album": {"id": "alb1", "name": "OK Computer", "images": [self.COVER]},
        }

        ct = convert_spotify_track_to_connector(payload)

        assert ct.album_facts.covers == (
            AlbumCover("https://i.scdn.co/image/cover", 640),
        )
        assert "images" not in ct.raw_metadata["album"]

    def test_what_the_payload_leaves_out_is_not_stated(self):
        payload = {
            **self.PAYLOAD,
            "album": {
                "name": "OK Computer",
                "album_type": "SINGLE",
                "release_date": "1997-05",
                "release_date_precision": "month",
                "images": [{"width": 640}, {"url": "https://img/any", "width": None}],
            },
        }

        assert convert_spotify_track_to_connector(payload).album_facts == AlbumFacts(
            format="single",
            release_date="1997-05",
            covers=(AlbumCover("https://img/any"),),
        )
        bare = {**self.PAYLOAD, "album": {"id": "alb1", "name": "OK Computer"}}
        assert convert_spotify_track_to_connector(bare).album_facts == AlbumFacts()


class TestAlbumPayload:
    def test_it_is_filed_under_the_requested_id_without_its_track_list(self):
        album = SpotifyFullAlbum.model_validate({
            "id": "new-id",
            "name": "Swim (Deluxe)",
            "artists": [{"id": "ar1", "name": "Caribou"}],
            "images": [{"url": "https://img/1", "width": 640, "height": 640}],
            "external_ids": {"upc": "0880319463921"},
            "tracks": {
                "items": [
                    {"id": "t1", "disc_number": 1, "track_number": 1},
                    # A local or removed track has no id to place.
                    {"id": None, "disc_number": 1, "track_number": 2},
                ]
            },
        })

        payload = spotify_album_payload("old-id", album)

        assert payload.record.connector_album_identifier == "old-id"
        assert payload.record.title == "Swim (Deluxe)"
        assert payload.record.barcode == "880319463921"
        assert payload.record.artists == (
            ConnectorArtistCredit("Caribou", connector_artist_identifier="ar1"),
        )
        assert payload.record.covers == (AlbumCover("https://img/1", 640),)
        assert "tracks" not in payload.record.raw_metadata
        assert payload.positions == (TrackPosition("t1", 1, 1),)


class TestPlaylistListing:
    @pytest.mark.parametrize(
        ("images", "cover"),
        [
            (
                [
                    {"url": "https://i.example/640.jpg"},
                    {"url": "https://i.example/60.jpg"},
                ],
                "https://i.example/640.jpg",
            ),
            ([], None),
            (None, None),
            ([{"height": 640}], None),
        ],
    )
    def test_the_cover_is_the_first_image(self, images, cover):
        playlist = convert_spotify_playlist_to_connector({
            "id": "p1",
            "name": "Mix",
            "images": images,
            "items": {"href": "", "total": 247},
        })

        assert (playlist.cover_url, playlist.track_count) == (cover, 247)
