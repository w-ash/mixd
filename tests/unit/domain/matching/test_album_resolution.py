"""Which album titles are editions of one album, and which are other works.

A wrong split can be joined later by the release group. A wrong merge cannot be
undone, so every doubtful qualifier stays in the title.
"""

import pytest

from src.domain.matching.album_resolution import album_identity_key


class TestEditionsShareAKey:
    @pytest.mark.parametrize(
        "edition",
        [
            "Nevermind",
            "NEVERMIND",
            "Nevermind (Remastered)",
            "Nevermind (Remastered 2011)",
            "Nevermind (2011 Re-Master)",
            "Nevermind (Deluxe Edition)",
            "Nevermind [Super Deluxe]",
            "Nevermind (30th Anniversary Super Deluxe)",
            "Nevermind (Expanded & Remastered)",
            "Nevermind (with Bonus Tracks)",
            "Nevermind (Bonus Track Version)",
            "Nevermind (Reissue)",
            "Nevermind (Original Mono Version)",
            "Nevermind (2018 Stereo Mix / Deluxe)",
            "Nevermind (Special Edition)",
            "Nevermind (Collector's Edition)",
            "Nevermind (Collector\u2019s Edition)",
            "Nevermind (Deluxe) [Remastered]",
            "Nevermind - Remastered",
            "Nevermind \u2013 Deluxe Edition",
            "Nevermind (Deluxe) - 2011 Remaster",
            "  Nevermind  (Remastered)  ",
            "Nevermind\u00a0(Deluxe\u00a0Edition)\u00a0",
        ],
    )
    def test_recognised_qualifiers_are_stripped(self, edition: str) -> None:
        assert album_identity_key(edition, "Nirvana") == ("nevermind", "nirvana")

    def test_the_artist_matches_as_the_matcher_spells_it(self) -> None:
        assert album_identity_key("Abbey Road", "The Beatles") == album_identity_key(
            "Abbey Road", "Beatles"
        )


class TestOtherWorksKeepTheirOwnKey:
    @pytest.mark.parametrize(
        "title",
        [
            "1989 (Taylor's Version)",
            "1989 (Live)",
            "1989 (Live / Deluxe Edition)",
            "1989 (Live from the 20th Anniversary Tour)",
            "1989 (The Remixes)",
            "1989 (Remix Edition)",
            "1989 (Acoustic Version)",
            "1989 (Instrumentals)",
            "1989 (Demos)",
            "1989 (Re-Recorded)",
            "1989 (Disc 2)",
            "1989 (2018 Mix)",
            "1989 - Live",
            "1989 - EP",
            "1989-Deluxe",
            "1989 Deluxe",
            "1989 (Deluxe",
        ],
    )
    def test_an_unrecognised_word_keeps_the_qualifier(self, title: str) -> None:
        assert album_identity_key(title, "Taylor Swift")[0] == title.lower()

    def test_a_re_recordings_own_edition_joins_the_re_recording(self) -> None:
        assert album_identity_key(
            "1989 (Taylor's Version) [Deluxe]", "Taylor Swift"
        ) == ("1989 (taylor's version)", "taylor swift")

    @pytest.mark.parametrize("title", ["(Remastered)", "(II)", "\u00f7", "( )"])
    def test_a_title_never_becomes_empty(self, title: str) -> None:
        assert album_identity_key(title, "Artist")[0] == title.lower()

    def test_a_symbol_only_artist_keeps_its_name(self) -> None:
        assert album_identity_key("Myth Takes", "!!!") == ("myth takes", "!!!")
