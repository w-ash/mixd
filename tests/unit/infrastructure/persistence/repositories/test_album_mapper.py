"""Which of an album's stored covers is shown."""

import pytest

from src.domain.entities.album_facts import AlbumCover
from src.infrastructure.persistence.repositories.album.mapper import cover_url


def _covers(*widths: int | None) -> list[AlbumCover]:
    return [AlbumCover(f"https://img/{width}", width) for width in widths]


class TestCoverUrl:
    def test_the_largest_wins_in_any_order(self) -> None:
        assert cover_url(_covers(64, 640, 300)) == "https://img/640"

    def test_one_with_no_width_is_the_last_choice(self) -> None:
        assert cover_url(_covers(None, 64)) == "https://img/64"
        assert cover_url(_covers(None)) == "https://img/None"

    @pytest.mark.parametrize(
        ("widths", "expected"),
        [
            pytest.param([640, 300, 64], 300, id="the smallest that is wide enough"),
            pytest.param([640, 128], 128, id="exactly wide enough"),
            pytest.param([None, 640], 640, id="a missing width is not wide enough"),
            pytest.param([64, 100, None], 100, id="only small ones: the largest"),
            pytest.param([None], None, id="only a missing width"),
        ],
    )
    def test_a_least_width_picks_the_thumbnail(self, widths, expected) -> None:
        assert cover_url(_covers(*widths), min_width=128) == f"https://img/{expected}"

    def test_an_album_with_no_covers_has_none(self) -> None:
        assert cover_url([]) is None
