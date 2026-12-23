"""Which album titles are editions of one album, and which are other works.

A wrong split can be joined later by the release group. A wrong merge cannot be
undone, so every doubtful qualifier stays in the title.
"""

from datetime import UTC, datetime
import subprocess
import sys
from uuid import UUID, uuid7

from attrs import evolve
import pytest

from src.config import create_matching_config
from src.domain.entities import ConnectorArtistCredit, Track
from src.domain.entities.album import Album, ConnectorAlbum, ConnectorAlbumPlacement
from src.domain.entities.track import ArtistCredit
from src.domain.matching.album_enrichment import ReleaseGroup
from src.domain.matching.album_resolution import (
    AlbumDescription,
    AlbumIntake,
    AlbumMintingPlan,
    AlbumSource,
    agreeing_release_groups,
    album_links,
    strip_edition_qualifiers,
)
from src.domain.matching.minting import MintWrites, mint_intake, mint_writes
from tests.fixtures import TEST_USER_ID, make_track


class TestEditionsShareATitle:
    @pytest.mark.parametrize(
        "edition",
        [
            "Nevermind",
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
        assert strip_edition_qualifiers(edition) == "Nevermind"


class TestOtherWorksKeepTheirOwnTitle:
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
        assert strip_edition_qualifiers(title) == title

    def test_a_re_recordings_own_edition_joins_the_re_recording(self) -> None:
        assert (
            strip_edition_qualifiers("1989 (Taylor's Version) [Deluxe]")
            == "1989 (Taylor's Version)"
        )

    @pytest.mark.parametrize("title", ["(Remastered)", "(II)", "\u00f7", "( )"])
    def test_a_title_never_becomes_empty(self, title: str) -> None:
        assert strip_edition_qualifiers(title) == title


class TestHostileTitles:
    """A title comes from outside, so no title may cost more than its length."""

    @pytest.mark.parametrize(
        ("title", "stripped"),
        [
            ("'X (' + 'special edition ' * 500 + '!'", "title"),
            ("'X - ' + 'special edition ' * 500 + '!'", "title"),
            ("'X' + ' - special edition' * 500 + ' - !'", "title"),
            ("'X (' + 'special edition ' * 500 + ')'", "'X'"),
            ("'X - ' + 'special edition ' * 500", "'X'"),
        ],
        ids=["bracketed", "dashed", "many-dashes", "bracketed-ok", "dashed-ok"],
    )
    def test_a_long_run_of_edition_words_finishes(
        self, title: str, stripped: str
    ) -> None:
        """In its own process: a regex that backtracks never yields to a timer."""
        code = (
            "from src.domain.matching.album_resolution import "
            "strip_edition_qualifiers\n"
            f"title = {title}\n"
            f"assert strip_edition_qualifiers(title) == {stripped}\n"
        )

        finished = subprocess.run([sys.executable, "-c", code], timeout=20, check=False)

        assert finished.returncode == 0


def _group(
    mbid: str, title: str, credit: str | None = "Radiohead", *secondary_types: str
) -> ReleaseGroup:
    return ReleaseGroup(
        mbid=mbid,
        title=title,
        primary_credit=credit,
        album_type="album",
        secondary_types=frozenset(secondary_types),
        first_release_date=None,
    )


def _edition_of(mbid: str, group_title: str, edition_title: str) -> ReleaseGroup:
    return evolve(
        _group(mbid, group_title, "Radiohead"), edition_titles=(edition_title,)
    )


def _described(title: str, *artists: str) -> AlbumDescription:
    return AlbumDescription(
        title=title, artists=tuple(ArtistCredit(credited_name=a) for a in artists)
    )


def _agreeing(description: AlbumDescription, *groups: ReleaseGroup) -> list[str]:
    return [group.mbid for group in agreeing_release_groups(description, groups)]


class TestReleaseGroupAgreement:
    """Exactly one agreeing group identifies an album; two are a tie."""

    @pytest.mark.parametrize(
        ("title", "artist", "group_title", "group_credit"),
        [
            ("NEVERMIND (Remastered)", "Nirvana", "Nevermind", "Nirvana"),
            ("Myth Takes", "!!!", "Myth Takes", "!!!"),
            ("Abbey Road", "Beatles", "Abbey Road", "The Beatles"),
            (
                "1989 (Taylor's Version)",
                "Taylor Swift",
                "1989 (Taylor\u2019s Version)",
                "Taylor Swift",
            ),
            ("\u00f7", "Ed Sheeran", "\u00f7", "Ed Sheeran"),
        ],
    )
    def test_the_stripped_title_and_primary_credit_identify(
        self, title: str, artist: str, group_title: str, group_credit: str
    ) -> None:
        assert _agreeing(
            _described(title, artist), _group("rg-1", group_title, group_credit)
        ) == ["rg-1"]

    @pytest.mark.parametrize(
        ("title", "artist", "group_title", "group_credit"),
        [
            # The re-recording is another work, in either direction.
            ("1989 (Taylor's Version)", "Taylor Swift", "1989", "Taylor Swift"),
            ("1989", "Taylor Swift", "1989 (Taylor's Version)", "Taylor Swift"),
            # The same title by someone else, and a near miss on each side.
            ("1989", "Taylor Swift", "1989", "Ryan Adams"),
            ("Currents", "Tame Impala", "Currents B-Sides & Remixes", "Tame Impala"),
            ("Swim", "Caribou", "Swim", "Caribou Tribute"),
            ("Swim", "Caribou", "Swim", None),
            ("Myth Takes", "!!!", "Myth Takes", "???"),
            # Two titles that are only symbols are not one empty title.
            ("\u00f7", "Ed Sheeran", "=", "Ed Sheeran"),
        ],
    )
    def test_anything_less_than_both_agrees_with_nothing(
        self, title: str, artist: str, group_title: str, group_credit: str | None
    ) -> None:
        assert (
            _agreeing(
                _described(title, artist), _group("rg-1", group_title, group_credit)
            )
            == []
        )

    def test_a_tie_names_every_group(self) -> None:
        """The title track's single has the album's title and artist."""
        assert _agreeing(
            _described("Swim", "Caribou"),
            _group("rg-album", "Swim", "Caribou"),
            _group("rg-single", "Swim", "Caribou"),
        ) == ["rg-album", "rg-single"]

    def test_one_group_seen_twice_is_no_tie(self) -> None:
        assert _agreeing(
            _described("OK Computer", "Radiohead"),
            _group("rg-1", "OK Computer"),
            _group("rg-1", "OK Computer"),
        ) == ["rg-1"]

    def test_only_the_first_credit_counts(self) -> None:
        group = _group("rg-1", "Lux Prima", "Karen O")

        assert _agreeing(_described("Lux Prima", "Karen O", "Danger Mouse"), group) == [
            "rg-1"
        ]
        assert (
            _agreeing(_described("Lux Prima", "Danger Mouse", "Karen O"), group) == []
        )

    @pytest.mark.parametrize(
        ("title", "secondary_type", "agrees"),
        [
            ("Swim", "live", False),
            ("Swim", "remix", False),
            ("Swim (Live)", "live", True),
            ("Swim: Live at the Barbican", "live", True),
            ("Swim Remixes", "remix", True),
            ("Swim (Remixed)", "remix", True),
            ("Swim (Live)", "remix", False),
            ("Alive", "live", False),
            ("Swim", "demo", False),
            ("Swim (Demos)", "demo", True),
            ("Demolition", "demo", False),
            ("Swim", "compilation", True),
        ],
    )
    def test_a_version_group_needs_a_title_that_says_so(
        self, title: str, secondary_type: str, agrees: bool
    ) -> None:
        group = _group("rg-1", title, "Caribou", secondary_type)

        assert bool(_agreeing(_described(title, "Caribou"), group)) is agrees

    @pytest.mark.parametrize(
        ("title", "agreeing"),
        [
            ("Swim - EP", "ep"),
            ("Swim - Single", "single"),
            ("Swim (Deluxe Edition) - Single", "single"),
            ("Swim - EP (Deluxe Edition)", "ep"),
        ],
    )
    def test_apples_format_ending_names_the_type_not_the_title(
        self, title: str, agreeing: str
    ) -> None:
        """The EP or the single of an album must not take the album's identity."""
        groups = [
            evolve(_group(str(kind), "Swim", "Caribou"), album_type=kind)
            for kind in ("album", "ep", "single", None)
        ]

        assert _agreeing(_described(title, "Caribou"), *groups) == [agreeing]

    def test_a_title_that_only_ends_in_the_word_keeps_it(self) -> None:
        group = _group("rg-1", "Swim", "Caribou")

        assert _agreeing(_described("Swim EP", "Caribou"), group) == []

    def test_an_editions_own_title_names_its_group(self) -> None:
        """OKNOTOK is a release of OK Computer, not a work of its own."""
        described = _described("OK Computer OKNOTOK 1997 2017", "Radiohead")

        assert _agreeing(
            described,
            _edition_of("rg-okc", "OK Computer", "OK Computer OKNOTOK 1997 2017"),
        ) == ["rg-okc"]
        assert _agreeing(described, _edition_of("rg-1", "Now 38", "Now 38")) == []

    def test_an_album_with_no_single_artist_never_agrees(self) -> None:
        assert (
            _agreeing(
                _described("Greatest Hits"),
                _group("rg-1", "Greatest Hits", "Various Artists"),
            )
            == []
        )


CONFIG = create_matching_config()
NOW = datetime(2026, 12, 22, tzinfo=UTC)


def _credit(name: str, identifier: str | None = None) -> ConnectorArtistCredit:
    return ConnectorArtistCredit(
        credited_name=name, connector_artist_identifier=identifier
    )


def _source(
    key: str,
    identifier: str | None,
    title: str | None,
    *,
    album_artists: tuple[ConnectorArtistCredit, ...] = (),
    track_artist: str = "Nirvana",
) -> AlbumSource:
    return AlbumSource(
        key=key,
        placement=ConnectorAlbumPlacement(
            album_identifier=identifier,
            title=title,
            artists=album_artists,
            raw_metadata={"id": "raw-id", "name": "Raw"},
            disc_number=1,
            track_number=1,
        ),
        track_artists=(_credit(track_artist, f"artist-{track_artist}"),),
    )


def _intake(
    sources: list[AlbumSource],
    canonicals: dict[str, Track] | None = None,
    *,
    connector: str = "spotify",
) -> AlbumIntake:
    if canonicals is None:
        canonicals = {source.key: make_track() for source in sources}
    return mint_intake(AlbumMintingPlan(), connector, sources, canonicals)


def _stored(**titles: str) -> dict[str, ConnectorAlbum]:
    return {
        identifier: ConnectorAlbum(
            connector_name="spotify",
            connector_album_identifier=identifier,
            title=title,
            artists=(),
        )
        for identifier, title in titles.items()
    }


def _writes(
    intake: AlbumIntake,
    stored: dict[str, ConnectorAlbum],
    owners: dict[UUID, Album] | None = None,
) -> MintWrites[Album]:
    return mint_writes(
        AlbumMintingPlan(),
        intake,
        stored,
        owners or {},
        connector="spotify",
        user_id=TEST_USER_ID,
        config=CONFIG,
        now=NOW,
    )


class TestAlbumIntake:
    def test_the_typed_album_id_is_claimed_not_the_payloads(self) -> None:
        assert _intake([
            _source("t1", "al-1", "Nevermind"),
            _source("t2", "al-1", "Nevermind"),
            _source("t3", "al-2", "Bleach"),
        ]).identifiers == ["al-1", "al-2"]

    def test_a_placement_without_an_id_or_a_title_claims_nothing(self) -> None:
        assert (
            _intake([
                _source("t1", None, "Nevermind"),
                _source("t2", "al-1", None),
            ]).identifiers
            == []
        )

    def test_a_connector_that_names_albums_by_string_claims_nothing(self) -> None:
        sources = [_source("t1", "Nevermind", "Nevermind")]

        assert _intake(sources, connector="lastfm").identifiers == []

    def test_a_track_already_on_an_album_claims_nothing(self) -> None:
        assert (
            _intake(
                [_source("t1", "al-1", "Nevermind")],
                {"t1": make_track(album_id=uuid7())},
            ).identifiers
            == []
        )

    def test_one_track_on_two_albums_claims_only_the_first(self) -> None:
        """The second album would be minted with no track on it."""
        canonical = make_track()
        intake = _intake(
            [_source("t1", "al-1", "Nevermind"), _source("t2", "si-1", "Lithium")],
            {"t1": canonical, "t2": canonical},
        )

        assert intake.identifiers == ["al-1"]


class TestAlbumWrites:
    def test_a_new_id_mints_an_album_and_places_its_tracks(self) -> None:
        # Stored high id first, so the fills show their own order.
        canonicals = {
            "t1": make_track(UUID(int=2)),
            "t2": make_track(UUID(int=1)),
        }
        nirvana = (_credit("Nirvana", "sp-nirvana"),)
        intake = _intake(
            [
                _source("t1", "al-1", "Nevermind (Remastered)", album_artists=nirvana),
                _source("t2", "al-1", "Nevermind (Remastered)", album_artists=nirvana),
            ],
            canonicals,
        )
        stored = _stored(**{"al-1": "Nevermind (Remastered)"})

        writes = _writes(intake, stored)

        (album,) = writes.entities
        assert album.title == "Nevermind"
        assert album.user_id == TEST_USER_ID
        assert [credit.credited_name for credit in album.artists] == ["Nirvana"]
        assert album.is_various is False
        (row,) = writes.mapping_rows
        assert row["album_id"] == album.id
        assert row["connector_album_id"] == stored["al-1"].id
        assert row["match_method"] == "direct"
        assert row["confidence"] >= 85
        assert row["confidence_evidence"]["level"] == "connector_id"
        links = album_links(intake, canonicals, writes.owner_ids)
        # Listed by track id, whatever the order of the payloads.
        assert list(links) == [UUID(int=1), UUID(int=2)]
        assert links == {
            UUID(int=1): album.id,
            UUID(int=2): album.id,
        }
        assert intake.credits == {"al-1": nirvana}

    def test_a_held_id_reuses_its_album_whatever_the_title_says(self) -> None:
        intake = _intake([_source("t1", "al-1", "Nevermind")])
        stored = _stored(**{"al-1": "Nevermind"})
        owner = Album(
            title="Renamed by hand",
            user_id=TEST_USER_ID,
            artists=(ArtistCredit(credited_name="Nirvana"),),
        )

        writes = _writes(intake, stored, {stored["al-1"].id: owner})

        assert writes.entities == ()
        assert writes.mapping_rows == ()
        assert writes.owner_ids == {"al-1": owner.id}
        assert writes.reused == (owner.id,)

    def test_a_re_recording_is_a_second_album(self) -> None:
        writes = _writes(
            _intake([
                _source("t1", "al-1", "1989"),
                _source("t2", "al-2", "1989 (Taylor's Version)"),
            ]),
            _stored(**{"al-1": "1989", "al-2": "1989 (Taylor's Version)"}),
        )

        assert [album.title for album in writes.entities] == [
            "1989",
            "1989 (Taylor's Version)",
        ]
        assert writes.owner_ids["al-1"] != writes.owner_ids["al-2"]

    def test_an_identifier_without_a_stored_record_is_not_minted(self) -> None:
        intake = _intake([_source("t1", "al-1", "Nevermind")])
        writes = _writes(intake, {})

        assert writes.entities == ()
        assert album_links(intake, {"t1": make_track()}, writes.owner_ids) == {}


class TestAlbumCredits:
    """Who a new album is by, and when it is a various-artists album."""

    @staticmethod
    def _minted(sources: list[AlbumSource]) -> Album:
        (album,) = _writes(
            _intake(sources), _stored(**{"al-1": "For the Birds"})
        ).entities
        return album

    def test_the_services_album_credit_outranks_the_tracks(self) -> None:
        album = self._minted([
            _source(
                "t1",
                "al-1",
                "For the Birds",
                album_artists=(_credit("Karen O"), _credit("Danger Mouse")),
                track_artist="A Guest",
            )
        ])

        assert [credit.credited_name for credit in album.artists] == [
            "Karen O",
            "Danger Mouse",
        ]

    def test_a_various_artists_credit_is_a_flag_not_an_artist(self) -> None:
        album = self._minted([
            _source(
                "t1",
                "al-1",
                "For the Birds",
                album_artists=(_credit("Various Artists", "sp-va"),),
            )
        ])

        assert album.artists == ()
        assert album.is_various is True

    @pytest.mark.parametrize(
        ("track_artists", "credited", "is_various"),
        [
            (["Beatles", "The Beatles", "Yoko Ono"], ["Beatles"], False),
            (["Beck", "Yo La Tengo"], [], True),
            # A joined credit counts for its first name when that name also
            # stands alone on one of the tracks.
            (["Beck", "Beck & Bat for Lashes", "Beck, Feist"], ["Beck"], False),
            (["Beck feat. Feist", "Beck"], ["Beck"], False),
            (["Simon & Garfunkel", "Simon & Garfunkel"], ["Simon & Garfunkel"], False),
            (
                ["Simon & Garfunkel", "Simon & Garfunkel feat. Dave Brubeck"],
                ["Simon & Garfunkel"],
                False,
            ),
            # Nothing stands alone, so nothing is split.
            (["Beck & Bat for Lashes", "Beck & Feist"], [], True),
            # The name must end where the credit joins the next one.
            (["Justice", "Justice Der", "Yo La Tengo"], [], True),
        ],
    )
    def test_without_an_album_credit_most_of_the_tracks_decide(
        self, track_artists: list[str], credited: list[str], is_various: bool
    ) -> None:
        album = self._minted([
            _source(f"t{index}", "al-1", "For the Birds", track_artist=artist)
            for index, artist in enumerate(track_artists)
        ])

        assert [credit.credited_name for credit in album.artists] == credited
        assert album.is_various is is_various
