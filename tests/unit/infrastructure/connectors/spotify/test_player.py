"""What Spotify's answer about the player means in mixd's terms, and its pause."""

import pytest

from src.domain.entities.playback import PlayingItem
from src.domain.exceptions import RequestTurnedAwayError
from src.infrastructure.connectors.spotify.conversions import convert_spotify_playing
from src.infrastructure.connectors.spotify.models import SpotifyCurrentlyPlaying
from src.infrastructure.connectors.spotify.player import PlayerPause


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
        """It can't be found again, so it can't be tagged."""
        playback = _playback(
            {
                "id": None,
                "is_local": True,
                "type": "track",
                "name": "Demo",
                "artists": [{"name": "A Friend"}, {"name": ""}],
                "album": {"name": "", "images": None},
                "duration_ms": None,
            },
            "track",
        )

        assert playback is not None
        assert playback.item == PlayingItem(
            kind="local_file", title="Demo", artists=("A Friend",)
        )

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


class TestPause:
    def test_a_shorter_pause_does_not_end_a_longer_one(self):
        """Two requests can be under way when the quota ends."""
        now = [100.0]
        pause = PlayerPause(clock=lambda: now[0])
        pause.begin(600)
        pause.begin(5)
        now[0] += 10

        with pytest.raises(RequestTurnedAwayError) as turned_away:
            pause.raise_if_on()

        assert turned_away.value.retry_after_seconds == 590
        now[0] += 590
        assert pause.raise_if_on() is None
