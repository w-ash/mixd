"""Which album titles are editions of one album, and which are other works.

A wrong split can be joined later by the release group. A wrong merge cannot be
undone, so every doubtful qualifier stays in the title.
"""

from datetime import UTC, datetime
from itertools import permutations
import subprocess
import sys
from typing import Any
from uuid import UUID, uuid7

from attrs import evolve
import pytest

from src.config import create_matching_config
from src.domain.entities import ConnectorArtistCredit, Track
from src.domain.entities.album import Album, ConnectorAlbum, ConnectorAlbumPlacement
from src.domain.entities.album_facts import AlbumFacts
from src.domain.entities.track import ArtistCredit
from src.domain.matching.album_enrichment import ReleaseGroup
from src.domain.matching.album_resolution import (
    AlbumDescription,
    AlbumIntake,
    AlbumMintingPlan,
    AlbumSource,
    NamedTracks,
    ShelvedAlbum,
    agreeing_release_groups,
    album_links,
    is_edition_of,
    joined_by_barcode,
    joined_by_release_group,
    placements_by_name,
    release_group_by_barcode,
    settle_names,
    strip_edition_qualifiers,
    tracks_named_only,
    with_stated_credit,
)
from src.domain.matching.minting import MintWrites, mint_intake, mint_writes
from tests.fixtures import TEST_USER_ID, make_track
from tests.fixtures.album_pairs import (
    ALBUM_PAIRS,
    BARCODE_PAIRS,
    UNSETTLED_PAIRS,
    Edition,
    Pair,
)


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
            "1989 - The Album",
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

    @pytest.mark.parametrize(
        "title", ["(Remastered)", "(Deluxe) - Remastered", "(II)", "\u00f7", "( )"]
    )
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

    @pytest.mark.parametrize(
        ("formats", "agreeing"),
        [
            (("album",), ["album", "other", "None"]),
            (("compilation",), ["album", "other", "None"]),
            (("single",), ["ep", "single", "other", "None"]),
            (("ep",), ["ep", "single", "other", "None"]),
            # One service calls it a single and another an EP: still no album.
            (("ep", "single"), ["ep", "single", "other", "None"]),
            ((), ["album", "ep", "single", "other", "None"]),
            # The services do not agree, so neither one decides.
            (("album", "single"), ["album", "ep", "single", "other", "None"]),
        ],
        ids=str,
    )
    def test_what_the_services_call_it_tells_an_lp_from_its_single(
        self, formats: tuple[str, ...], agreeing: list[str]
    ) -> None:
        groups = [
            evolve(_group(str(kind), "Swim", "Caribou"), album_type=kind)
            for kind in ("album", "ep", "single", "other", None)
        ]
        described = evolve(_described("Swim", "Caribou"), formats=frozenset(formats))

        assert _agreeing(described, *groups) == agreeing

    def test_a_title_that_only_ends_in_the_word_keeps_it(self) -> None:
        group = _group("rg-1", "Swim", "Caribou")

        assert _agreeing(_described("Swim EP", "Caribou"), group) == []

    def test_an_album_with_no_single_artist_never_agrees(self) -> None:
        assert (
            _agreeing(
                _described("Greatest Hits"),
                _group("rg-1", "Greatest Hits", "Various Artists"),
            )
            == []
        )


class TestReleaseGroupByBarcode:
    @staticmethod
    def _found(description: AlbumDescription, *hits: ReleaseGroup) -> str | None:
        group = release_group_by_barcode(description, hits)
        return group.mbid if group else None

    @pytest.mark.parametrize(
        ("title", "artist"),
        [
            ("OK Computer", "Radiohead"),
            # Another spelling of one of the two is still the same product.
            ("OK Computer / Airbag", "Radiohead"),
            ("OK Computer", "Radio Head"),
        ],
        ids=["both", "artist", "title"],
    )
    def test_the_title_or_the_artist_confirms_the_barcode(
        self, title: str, artist: str
    ) -> None:
        described = _described(title, artist)

        assert self._found(described, _group("rg-1", "OK Computer")) == "rg-1"

    def test_the_title_of_the_edition_confirms_it_too(self) -> None:
        """OKNOTOK is a release of OK Computer, not a work of its own."""
        edition = evolve(
            _group("rg-okc", "OK Computer", None),
            edition_titles=("OK Computer OKNOTOK 1997 2017",),
        )

        described = _described("OK Computer OKNOTOK 1997 2017", "Radiohead")
        assert self._found(described, edition) == "rg-okc"

    def test_a_product_that_shares_only_the_barcode_is_refused(self) -> None:
        described = _described("Swim", "Caribou")

        assert self._found(described, _group("rg-1", "Grunge Is Dead")) is None

    def test_barcodes_that_lead_to_two_groups_lead_to_none(self) -> None:
        described = _described("OK Computer", "Radiohead")
        album, other = _group("rg-1", "OK Computer"), _group("rg-2", "OK Computer")

        assert self._found(described, album, album) == "rg-1"
        assert self._found(described, album, other) is None
        assert self._found(described) is None

    def test_a_compilation_has_only_its_title_to_agree_by(self) -> None:
        described = _described("Now 45")
        various = _group("rg-1", "Now 45", "Various Artists")

        assert self._found(described, various) == "rg-1"
        assert self._found(described, _group("rg-1", "Now 38", None)) is None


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
            facts=AlbumFacts(),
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
    *,
    shelved: list[ShelvedAlbum] | None = None,
) -> MintWrites[Album]:
    plan = AlbumMintingPlan()
    described, name_owners = settle_names(plan.describe(intake, stored), shelved or [])
    return mint_writes(
        plan,
        described,
        stored,
        owners or {},
        name_owners=name_owners,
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

    def test_a_track_that_claims_nothing_does_not_end_the_batch(self) -> None:
        assert _intake([
            _source("t1", None, "Nevermind"),
            _source("t2", "al-1", "Bleach"),
        ]).identifiers == ["al-1"]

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

    def test_the_rest_of_the_batch_is_minted_without_the_missing_record(self) -> None:
        writes = _writes(
            _intake([
                _source("t1", "al-1", "Nevermind"),
                _source("t2", "al-2", "Bleach"),
            ]),
            _stored(**{"al-2": "Bleach"}),
        )

        assert [album.title for album in writes.entities] == ["Bleach"]
        assert list(writes.owner_ids) == ["al-2"]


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


def _shelved(
    *editions: Edition, tracks: int = 3, added: int = 1, **album
) -> ShelvedAlbum:
    """An album the user has, as its editions describe it. ``added`` is its day."""
    first = editions[0]
    various = first.artists == ("Various Artists",)
    return ShelvedAlbum(
        album=Album(
            title=strip_edition_qualifiers(first.title),
            user_id=TEST_USER_ID,
            artists=[]
            if various
            else [ArtistCredit(credited_name=name) for name in first.artists],
            is_various=various,
            **album,
        ),
        created_at=datetime(2026, 1, added, tzinfo=UTC),
        tracks=tracks,
        editions=tuple(_record(edition, stored=True) for edition in editions),
        line_up=first.artists,
        track_artist_ids=frozenset(
            (edition.service, edition.ids()[0]) for edition in editions
        ),
    )


def _credits_of(edition: Edition) -> tuple[ConnectorArtistCredit, ...]:
    return tuple(map(_credit, edition.artists, edition.ids(), strict=True))


def _record(
    edition: Edition, *, stored: bool = False, family: str | None = None
) -> ConnectorAlbum:
    """The service's album. Only a stored one carries its credits."""
    return ConnectorAlbum(
        connector_name=edition.service,
        connector_album_identifier=f"al-{id(edition)}",
        title=edition.title,
        artists=_credits_of(edition) if stored and edition.states_credit else (),
        family_identifier=family,
        format=edition.format,
        release_date=edition.released,
        barcode=edition.barcode,
    )


def _imported(
    *editions: Edition, shelved: list[ShelvedAlbum], family: str | None = None
) -> MintWrites[Album]:
    """What one batch of new service albums writes, with one track on each."""
    records = [_record(edition, family=family) for edition in editions]
    sources = [
        AlbumSource(
            key=record.connector_album_identifier,
            placement=ConnectorAlbumPlacement(
                album_identifier=record.connector_album_identifier,
                title=record.title,
                artists=_credits_of(edition) if edition.states_credit else (),
                facts=AlbumFacts(),
                disc_number=None,
                track_number=None,
            ),
            track_artists=_credits_of(edition),
        )
        for edition, record in zip(editions, records, strict=True)
    ]
    return _writes(
        _intake(sources),
        {record.connector_album_identifier: record for record in records},
        shelved=shelved,
    )


def _joins(edition: Edition, *shelved: ShelvedAlbum, family: str | None = None) -> bool:
    """Whether a new service album joins the first album the user has."""
    writes = _imported(edition, shelved=list(shelved), family=family)
    # Joined or minted, the record is mapped to what its tracks go on.
    (row,) = writes.mapping_rows
    (owner,) = writes.owner_ids.values()
    assert row["album_id"] == owner
    if writes.entities:
        return False
    assert owner == shelved[0].album.id
    return True


def _pairs(pairs: tuple[Pair, ...]) -> pytest.MarkDecorator:
    # mutmut selects tests by name, and pytest escapes a non-ASCII name anew each time.
    return pytest.mark.parametrize(
        "pair", pairs, ids=lambda pair: pair.id.encode("ascii", "replace").decode()
    )


_SWIM = Edition("Swim", ("Caribou",))


class TestJoiningByName:
    @_pairs(ALBUM_PAIRS)
    def test_a_pair_joins_in_either_order_or_never(self, pair: Pair) -> None:
        assert _joins(pair.other, _shelved(pair.one)) is pair.joins
        assert _joins(pair.one, _shelved(pair.other)) is pair.joins

    @_pairs(tuple(p for p in ALBUM_PAIRS if p.one.service == p.other.service))
    def test_a_pair_in_one_batch_ends_the_same(self, pair: Pair) -> None:
        writes = _imported(pair.one, pair.other, shelved=[])

        assert len(writes.entities) == (1 if pair.joins else 2)
        assert len(writes.mapping_rows) == 2

    @pytest.mark.xfail(strict=True, reason="no service states the difference")
    @_pairs(UNSETTLED_PAIRS)
    def test_a_pair_that_cannot_be_told_apart(self, pair: Pair) -> None:
        assert _joins(pair.other, _shelved(pair.one)) is pair.joins

    def test_the_single_beside_the_album_leaves_no_doubt(self) -> None:
        single = _shelved(evolve(_SWIM, format="single"))

        assert _joins(evolve(_SWIM, title="Swim (Deluxe)"), _shelved(_SWIM), single)

    def test_two_albums_with_the_name_are_a_doubt(self) -> None:
        deluxe = evolve(_SWIM, title="Swim (Deluxe)")

        assert not _joins(deluxe, _shelved(_SWIM), _shelved(_SWIM))

    def test_an_edition_of_two_recordings_joins_neither(self) -> None:
        """The deluxe edition can be of the first or of the second."""
        first = Edition("Halloween", ("John Carpenter",), released="1978")
        second = evolve(first, released="2018")
        deluxe = evolve(first, title="Halloween (Deluxe)", released="2019")

        assert len(_imported(first, second, deluxe, shelved=[]).entities) == 3
        assert not _joins(deluxe, _shelved(first), _shelved(second))

    def test_the_plain_edition_of_a_joined_album_still_dates_it(self) -> None:
        plain = Edition("Halloween", ("John Carpenter",), released="1978")
        joined = _shelved(
            evolve(plain, title="Halloween (Deluxe)", released="2018"), plain
        )

        assert not _joins(evolve(plain, released="2018"), joined)

    @pytest.mark.parametrize(
        "album",
        [
            {"album_type": "single"},
            {"album_type": "ep"},
            *(
                {"secondary_types": {v}}
                for v in ("live", "remix", "demo", "compilation")
            ),
        ],
        ids=str,
    )
    def test_what_musicbrainz_calls_something_else_never_joins(
        self, album: dict[str, Any]
    ) -> None:
        assert not _joins(_SWIM, _shelved(_SWIM, **album))

    def test_another_release_group_is_another_work(self) -> None:
        shelved = _shelved(_SWIM, release_group_mbid="rg-1", album_type="album")
        release = evolve(_SWIM, service="musicbrainz")

        assert not _joins(release, shelved, family="rg-2")
        assert _joins(release, shelved, family="rg-1")

    def test_a_guessed_credit_is_not_the_whole_credit(self) -> None:
        """The import credits the artist of most tracks when no service does."""
        guessed = evolve(_shelved(_SWIM), line_up=(), editions=())

        assert not _joins(_SWIM, guessed)

    @pytest.mark.parametrize(
        ("album_credit", "line_ups", "joins"),
        [
            ((), [("Caribou",), ("Caribou",)], True),
            # The user's tracks do not agree on who the album is by.
            ((), [("Caribou",), ("Caribou", "Koushik")], False),
            # A guest on one track does not change what the service states.
            (("Caribou",), [("Caribou",), ("Caribou", "Koushik")], True),
        ],
        ids=["tracks-agree", "tracks-differ", "service-states"],
    )
    def test_whose_album_it_is_must_be_beyond_doubt(
        self,
        album_credit: tuple[str, ...],
        line_ups: list[tuple[str, ...]],
        joins: bool,
    ) -> None:
        record = _record(_SWIM)
        placement = ConnectorAlbumPlacement(
            album_identifier=record.connector_album_identifier,
            title=record.title,
            artists=tuple(map(_credit, album_credit)),
            facts=AlbumFacts(),
            disc_number=None,
            track_number=None,
        )
        intake = _intake([
            AlbumSource(f"t{number}", placement, tuple(map(_credit, line_up)))
            for number, line_up in enumerate(line_ups)
        ])
        # The user has an album under each of the line-ups.
        shelved = [
            _shelved(evolve(_SWIM, artists=line_up)) for line_up in set(line_ups)
        ]

        writes = _writes(
            intake, {record.connector_album_identifier: record}, shelved=shelved
        )

        assert (writes.entities == ()) is joins

    def test_a_shared_guest_does_not_make_two_artists_one(self) -> None:
        one = Edition("Bloom", ("Nirvana", "A Guest"), artist_id="nirvana-uk")
        other = evolve(one, artist_id="nirvana-us")

        assert len(_imported(one, other, shelved=[]).entities) == 2

    def test_an_album_named_after_both_of_its_artists_never_joins(self) -> None:
        """Two artists can name a second album after themselves, as one can."""
        named = Edition("Karen O & Danger Mouse", ("Karen O", "Danger Mouse"))

        assert not _joins(
            evolve(named, title="Karen O & Danger Mouse (Deluxe)"), _shelved(named)
        )

    def test_the_mapping_says_what_it_rests_on(self) -> None:
        writes = _imported(_SWIM, evolve(_SWIM, title="Swim (Deluxe)"), shelved=[])

        (album,) = writes.entities
        assert {
            (row["album_id"], row["match_method"], row["confidence_evidence"]["level"])
            for row in writes.mapping_rows
        } == {
            (album.id, "direct", "connector_id"),
            (album.id, "artist_title", "stripped_title"),
        }


class TestPlacingByName:
    def _placed(self, title: str, credit: str, *shelved: ShelvedAlbum) -> bool:
        track = uuid7()
        placements = placements_by_name([NamedTracks(title, credit, (track,))], shelved)
        assert placements in ({}, {track: shelved[0].album.id if shelved else None})
        return bool(placements)

    def test_a_track_goes_on_the_one_album_with_the_name(self) -> None:
        other = _shelved(evolve(_SWIM, artists=("Someone Else",)))

        assert self._placed("SWIM (Deluxe)", "caribou", _shelved(_SWIM), other)

    def test_a_doubt_places_nothing(self) -> None:
        single = _shelved(evolve(_SWIM, format="single"))
        unknown = _shelved(evolve(_SWIM, format=None))
        weezer = _shelved(Edition("Weezer", ("Weezer",)))
        bach = Edition("Goldberg Variations", ("Bach", "Glenn Gould"))

        assert not self._placed("Swim", "Caribou")
        assert not self._placed("Swim", "Caribou", _shelved(_SWIM), single)
        assert not self._placed("Swim", "Caribou", single)
        assert not self._placed("Swim", "Caribou", unknown)
        assert not self._placed("Weezer", "Weezer", weezer)
        # Someone else can play it too.
        assert not self._placed("Goldberg Variations", "Bach", _shelved(bach))

    def test_only_a_track_without_a_service_album_names_one(self) -> None:
        by_id, by_name = make_track(album="Swim"), make_track(album="Swim")
        placed = make_track(album="Swim", album_id=uuid7())
        silent = make_track(album=None)
        canonicals = {"id": by_id, "name": by_name, "placed": placed, "none": silent}
        sources = [
            _source("id", "al-1", "Swim"),
            *(_source(key, None, None) for key in ("name", "placed", "none")),
        ]

        assert [
            named.track_ids
            for named in tracks_named_only("spotify", sources, canonicals)
        ] == [(by_name.id,)]
        # A name is the only id that Last.fm has.
        assert [
            named.track_ids
            for named in tracks_named_only("lastfm", sources, canonicals)
        ] == [(by_id.id, by_name.id)]

    def test_the_name_is_the_tracks_own_or_else_the_payloads(self) -> None:
        canonicals = {
            "placed": make_track(album="Swim", album_id=uuid7()),
            "nameless": make_track(album=None),
            "own": make_track(album="Swim", artist="Caribou"),
            "payload": make_track(album=None, artist="Caribou"),
        }
        sources = [
            _source("placed", None, "Swim"),
            AlbumSource("nameless", placement=None, track_artists=()),
            _source("own", None, "Swim (Deluxe)"),
            _source("payload", None, "Swim"),
        ]

        assert tracks_named_only("spotify", sources, canonicals) == [
            NamedTracks(
                "Swim", "Caribou", (canonicals["own"].id, canonicals["payload"].id)
            )
        ]


def _on(edition: Edition = _SWIM, mbid: str | None = "rg-1", **fields) -> ShelvedAlbum:
    return _shelved(
        edition, **{"release_group_mbid": mbid, "album_type": "album"} | fields
    )


class TestJoiningByReleaseGroup:
    def test_the_album_the_user_had_first_stays(self) -> None:
        newer, older = _on(added=2, tracks=9), _on(added=1, tracks=1)
        other, unidentified = _on(mbid="rg-2", added=3), _on(mbid=None, added=4)

        assert joined_by_release_group([newer, older, other, unidentified]) == {
            newer.album.id: older.album.id
        }

    def test_of_two_from_one_moment_the_larger_stays(self) -> None:
        small, large = _on(tracks=1), _on(tracks=9)

        assert joined_by_release_group([small, large]) == {
            small.album.id: large.album.id
        }

    @_pairs(
        tuple(
            pair
            for pair in ALBUM_PAIRS
            # A search finds one group only for one title.
            if strip_edition_qualifiers(pair.one.title).casefold()
            == strip_edition_qualifiers(pair.other.title).casefold()
        )
    )
    def test_a_shared_group_proves_no_more_than_the_name(self, pair: Pair) -> None:
        joined = joined_by_release_group([_on(pair.one), _on(pair.other)])

        assert bool(joined) is pair.joins

    def test_a_barcode_that_led_to_the_wrong_group_joins_nothing(self) -> None:
        """Two albums by one artist: a join cannot be undone."""
        swim, flames = _on(), _on(Edition("Up in Flames", ("Caribou",)), added=2)
        deluxe = _on(Edition("Swim (Deluxe)", ("Caribou",)), added=3)

        assert joined_by_release_group([swim, flames, deluxe]) == {
            deluxe.album.id: swim.album.id
        }

    def test_every_album_of_one_work_joins_the_oldest(self) -> None:
        """A duplicate must never point at an album that is itself a duplicate."""
        oldest, *others = (_on(added=day) for day in (1, 2, 3))

        assert joined_by_release_group([*others, oldest]) == {
            other.album.id: oldest.album.id for other in others
        }


def _coded(title: str = "Swim", *barcodes: str, **fields) -> ShelvedAlbum:
    edition = Edition(title, ("Caribou",))
    return _shelved(*(evolve(edition, barcode=code) for code in barcodes), **fields)


class TestJoiningByBarcode:
    @_pairs(BARCODE_PAIRS)
    def test_a_pair_joins_in_either_order_or_never(self, pair: Pair) -> None:
        older, newer = _shelved(pair.one, added=1), _shelved(pair.other, added=2)
        expected = {newer.album.id: older.album.id} if pair.joins else {}

        assert joined_by_barcode([older, newer]) == expected
        assert joined_by_barcode([newer, older]) == expected

    @_pairs(BARCODE_PAIRS)
    def test_an_edition_that_no_album_holds_goes_by_the_same_rule(
        self, pair: Pair
    ) -> None:
        record = _record(pair.other, stored=True)

        assert is_edition_of(_shelved(pair.one), record) is pair.joins

    def test_two_release_groups_are_two_albums(self) -> None:
        one = _coded("Swim", "1", release_group_mbid="rg-1")
        other = _coded("Swim", "1", release_group_mbid="rg-2")
        unidentified = _coded("Swim", "1", added=3)

        assert joined_by_barcode([one, other]) == {}
        assert joined_by_barcode([one, unidentified]) == {
            unidentified.album.id: one.album.id
        }

    def test_an_album_joins_two_that_share_no_barcode(self) -> None:
        first, last = _coded("Swim", "1", added=1), _coded("Swim", "2", added=2)
        between = _coded("Swim", "1", "2", added=3)

        for order in permutations((first, last, between)):
            assert joined_by_barcode(order) == {
                last.album.id: first.album.id,
                between.album.id: first.album.id,
            }

    def test_two_barcodes_join_two_pairs(self) -> None:
        pairs = [
            (_coded(title, code, added=1), _coded(title, code, added=2))
            for title, code in (("Swim", "1"), ("Andorra", "2"))
        ]

        assert joined_by_barcode([one for pair in pairs for one in pair]) == {
            newer.album.id: older.album.id for older, newer in pairs
        }

    def test_one_objection_keeps_all_that_meet_apart(self) -> None:
        first = _coded("Swim", "1", release_group_mbid="rg-1")
        last = _coded("Swim", "2", release_group_mbid="rg-2")
        between = _coded("Swim", "1", "2")

        for order in permutations((first, last, between)):
            assert joined_by_barcode(order) == {}

    def test_an_album_whose_artists_nobody_states_proves_nothing(self) -> None:
        """It counts as various because no artist has most of its tracks."""
        unstated = Edition(
            "Now 45", ("Various Artists",), barcode="1", states_credit=False
        )

        assert joined_by_barcode([_shelved(unstated), _shelved(unstated)]) == {}


class TestTheCreditTheEditionStates:
    def test_a_compilation_stops_being_an_album_of_the_one_saved_artist(self) -> None:
        album = _shelved(Edition("Now 45", ("Caribou",))).album

        stated = with_stated_credit(album, [[_credit("Various Artists")]])

        assert (stated.artists, stated.is_various) == ((), True)

    def test_an_even_split_gets_the_artist_it_is_by(self) -> None:
        album = _shelved(Edition("Lux Prima", ("Various Artists",))).album

        stated = with_stated_credit(
            album,
            [
                [
                    ConnectorArtistCredit("Karen O", join_phrase=" & "),
                    _credit("Danger Mouse"),
                ]
            ],
        )

        assert [credit.credited_name for credit in stated.artists] == [
            "Karen O",
            "Danger Mouse",
        ]
        assert stated.artists_display == "Karen O & Danger Mouse"
        assert stated.is_various is False

    @pytest.mark.parametrize(
        ("artist", "stated"),
        [
            ("Caribou", []),
            ("Caribou", [[]]),
            ("Caribou", [[_credit("CARIBOU")]]),
            ("Various Artists", [[_credit("Various Artists")]]),
            # Another service writes it in another way.
            ("Caribou", [[_credit("Caribou & Koushik")], [_credit("Caribou")]]),
        ],
        ids=["none", "an-empty-one", "the-same", "various", "the-second"],
    )
    def test_the_same_name_or_none_changes_nothing(
        self, artist: str, stated: list[list[ConnectorArtistCredit]]
    ) -> None:
        """The same object: a run writes every album that comes back as another."""
        album = _shelved(evolve(_SWIM, artists=(artist,))).album

        assert with_stated_credit(album, stated) is album
