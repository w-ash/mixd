"""What Spotify's answer about the player means in mixd's terms."""

import pytest

from src.domain.entities.playback import PlayingItem
from src.infrastructure.connectors.spotify.conversions import convert_spotify_playing
from src.infrastructure.connectors.spotify.models import SpotifyCurrentlyPlaying


def _playback(item: dict[str, object] | None, kind: str, **answer: object):
    return convert_spotify_playing(
        SpotifyCurrentlyPlaying.model_validate(
            {"is_playing": True, "item": item, "currently_playing_type": kind} | answer
        )
    )


def _images(*widths: int) -> list[dict[str, object]]:
    return [{"url": f"https://img/{width}", "width": width} for width in widths]


class TestWhatPlays:
    def test_an_episode_names_its_podcast(self):
        playback = _playback(
            {
                "id": "episode-1",
                "type": "episode",
                "name": "The Pilot",
                "duration_ms": 1_800_000,
                "images": _images(640, 300, 64),
                "show": {"name": "Song Exploder"},
                "external_urls": {"spotify": "https://open.spotify.com/episode/1"},
            },
            "episode",
        )

        assert playback is not None
        assert playback.item == PlayingItem(
            kind="episode",
            title="The Pilot",
            artists=("Song Exploder",),
            image_url="https://img/300",
            duration_ms=1_800_000,
            url="https://open.spotify.com/episode/1",
        )

    def test_a_local_file_has_no_song_id(self):
        """It can't be found again, so it can't be tagged. Its catalog fields are null."""
        playback = _playback(
            {
                "id": None,
                "uri": "spotify:local:A+Friend:Tapes:Demo:180",
                "href": None,
                "is_local": True,
                "type": "track",
                "name": "Demo",
                "artists": [
                    {"id": None, "name": "A Friend", "type": "artist", "uri": None},
                    {"id": None, "name": ""},
                ],
                "album": {
                    "id": None,
                    "name": "Tapes",
                    "album_type": None,
                    "artists": [],
                    "images": [],
                    "release_date": None,
                    "release_date_precision": None,
                },
                "duration_ms": 180_000,
                "explicit": False,
                "external_ids": {},
                "external_urls": {},
            },
            "track",
        )

        assert playback is not None
        assert playback.item == PlayingItem(
            kind="local_file",
            title="Demo",
            artists=("A Friend",),
            duration_ms=180_000,
        )

    @pytest.mark.parametrize(
        ("item", "shown"),
        [
            (
                {"type": "track", "is_local": True}
                | dict.fromkeys((
                    "id",
                    "name",
                    "artists",
                    "album",
                    "duration_ms",
                    "external_urls",
                )),
                PlayingItem(kind="local_file", title="Untitled"),
            ),
            (
                {
                    "type": "track",
                    "id": None,
                    "artists": [None, {"name": None}],
                    "album": {"name": None, "artists": None, "images": [None]},
                    "external_urls": {"spotify": None},
                },
                PlayingItem(kind="local_file", title="Untitled"),
            ),
            (
                {"type": "episode"}
                | dict.fromkeys((
                    "id",
                    "name",
                    "show",
                    "images",
                    "duration_ms",
                    "external_urls",
                )),
                PlayingItem(kind="episode", title="Untitled episode"),
            ),
            (
                {"type": "episode", "show": {"name": None, "images": None}},
                PlayingItem(kind="episode", title="Untitled episode"),
            ),
        ],
        ids=["file", "file's parts", "episode", "episode's show"],
    )
    def test_only_the_kind_of_an_item_is_sure(
        self, item: dict[str, object], shown: PlayingItem
    ):
        playback = _playback(item, "track", progress_ms=None, actions=None)

        assert playback is not None
        assert playback.item == shown

    @pytest.mark.parametrize(
        ("kind", "is_playing", "shown"),
        [
            ("ad", True, "advert"),
            ("ad", False, "advert"),
            ("unknown", True, "unknown"),
            ("track", True, "unknown"),
            ("unknown", False, None),
        ],
    )
    def test_no_item_is_an_advert_or_nothing_known(
        self, kind: str, is_playing: bool, shown: str | None
    ):
        playback = _playback(None, kind, is_playing=is_playing)

        assert (playback and playback.item.kind) == shown

    def test_what_spotify_disallows_is_blocked(self):
        playback = _playback(
            None,
            "ad",
            actions={
                "disallows": {
                    "pausing": True,
                    "resuming": True,
                    "seeking": True,
                    "skipping_next": True,
                    "skipping_prev": False,
                    "toggling_shuffle": True,
                }
            },
        )

        assert playback is not None
        assert playback.blocked_actions == {"pause", "resume", "seek", "next"}

    @pytest.mark.parametrize(
        ("widths", "chosen"),
        [((640, 300, 64), 300), ((64, 640), 640), ((64, 32), 64)],
    )
    def test_the_cover_is_small_but_sharp(self, widths: tuple[int, ...], chosen: int):
        playback = _playback(
            {"id": "1", "type": "track", "album": {"images": _images(*widths)}},
            "track",
        )

        assert playback is not None
        assert playback.item.image_url == f"https://img/{chosen}"
