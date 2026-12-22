"""The cover-art accessor over the payloads services store for an album."""

import pytest

from src.infrastructure.persistence.repositories.album.mapper import cover_url


class TestCoverUrl:
    def test_the_largest_image_wins_in_any_order(self) -> None:
        payload = {
            "images": [
                {"url": "https://img/64", "width": 64, "height": 64},
                {"url": "https://img/640", "width": 640, "height": 640},
                {"url": "https://img/300", "width": 300, "height": 300},
            ]
        }

        assert cover_url(payload) == "https://img/640"

    def test_an_image_with_no_width_is_the_last_choice(self) -> None:
        sized = {"url": "https://img/64", "width": 64}
        unsized = {"url": "https://img/any", "width": None}

        assert cover_url({"images": [unsized, sized]}) == "https://img/64"
        assert cover_url({"images": [unsized]}) == "https://img/any"

    def test_an_image_with_no_url_is_passed_over(self) -> None:
        payload = {"images": [{"width": 640}, {"url": "https://img/300", "width": 300}]}

        assert cover_url(payload) == "https://img/300"

    @pytest.mark.parametrize(
        "payload",
        [
            {"id": "alb1", "name": "Kid A"},
            {"images": []},
            {"images": None},
            {"images": "https://img/640"},
            {"images": ["https://img/640"]},
        ],
    )
    def test_a_payload_that_states_no_image_has_no_cover(self, payload) -> None:
        assert cover_url(payload) is None
