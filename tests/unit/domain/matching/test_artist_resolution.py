"""The artist planner and the pure halves of the import-path minter.

Pure: owner probes are handed in as maps and outcomes asserted directly.
The planner is exercised against the real connector-id pricing;
``credited_artists``, ``mint_writes`` and ``credit_links`` against credits
shaped like the connectors'.
"""

from datetime import UTC, datetime
from uuid import UUID, uuid7

import pytest

from src.config import create_matching_config
from src.domain.entities import ArtistCredit, ConnectorArtistCredit, Track
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.matching.artist_resolution import (
    ArtistCreditSource,
    ArtistDescription,
    ArtistIntake,
    ArtistMintingPlan,
    ArtistResolutionRules,
    artist_identity_key,
    credit_links,
    credited_artists,
)
from src.domain.matching.canonical_resolution import Described, plan_resolution
from src.domain.matching.minting import MintWrites, mint_intake, mint_writes
from tests.fixtures import TEST_USER_ID

CONFIG = create_matching_config()
NOW = datetime(2026, 9, 19, tzinfo=UTC)


def _described(
    identifier: str, name: str, strong_id: str
) -> Described[str, ArtistDescription]:
    return Described(
        key=identifier,
        description=ArtistDescription(name=name),
        strong_id=strong_id,
        name_key=None,
    )


def _plan(
    described: list[Described[str, ArtistDescription]],
    strong_owners: dict[str, Artist],
):
    """The planner under the artist rules, as the minting walk calls it."""
    return plan_resolution(
        described,
        strong_owners=strong_owners,
        name_owners={},
        rules=ArtistResolutionRules(CONFIG),
    )


def _writes(
    intake: ArtistIntake,
    stored: dict[str, ConnectorArtist],
    owners: dict[UUID, Artist] | None = None,
) -> MintWrites[Artist]:
    plan = ArtistMintingPlan()
    return mint_writes(
        plan,
        plan.describe(intake, stored),
        stored,
        owners or {},
        name_owners={},
        connector="spotify",
        user_id=TEST_USER_ID,
        config=CONFIG,
        now=NOW,
    )


def _stored(connector: str, *identifiers: str) -> dict[str, ConnectorArtist]:
    return {
        identifier: ConnectorArtist(
            connector_name=connector,
            connector_artist_identifier=identifier,
            name=identifier.title(),
        )
        for identifier in identifiers
    }


class TestRules:
    def test_identity_key_normalizes_the_name(self):
        assert artist_identity_key(ArtistDescription(name="The Beatles")) == "beatles"

    def test_a_name_never_matches_on_the_import_path(self):
        rules = ArtistResolutionRules(CONFIG)
        assert (
            rules.same(
                ArtistDescription(name="Justice"), ArtistDescription(name="Justice")
            )
            is None
        )

    def test_a_strong_match_is_never_suspect_and_is_priced_at_the_id_tier(self):
        rules = ArtistResolutionRules(CONFIG)
        evidence, suspect = rules.strong_match(
            ArtistDescription(name="Ye"), ArtistDescription(name="Kanye West")
        )
        assert suspect is False
        assert evidence.method == "direct"
        assert evidence.zone == "accept"
        assert evidence.evidence is not None
        assert evidence.evidence["level"] == "connector_id"
        # The planner and the stored evidence state one weight.
        assert evidence.match_weight == pytest.approx(
            evidence.evidence["match_weight"], abs=1e-4
        )
        assert (
            rules.creation(ArtistDescription(name="Ye")).confidence
            == evidence.confidence
        )


class TestPlan:
    def test_a_strong_owner_is_reused(self):
        owner = Artist(name="Caribou", user_id=TEST_USER_ID)
        plan = _plan([_described("sp-1", "Caribou", "row-1")], {"row-1": owner})
        outcome = plan["sp-1"]
        assert outcome.kind == "reuse"
        assert outcome.canonical is owner

    def test_a_strong_id_without_an_owner_is_created_with_the_id(self):
        plan = _plan([_described("sp-1", "Caribou", "row-1")], {})
        outcome = plan["sp-1"]
        assert outcome.kind == "create"
        assert outcome.strong_id == "row-1"
        assert outcome.refusal is None

    def test_same_name_different_ids_are_two_creations(self):
        plan = _plan(
            [
                _described("sp-1", "Justice", "row-1"),
                _described("sp-2", "Justice", "row-2"),
            ],
            {},
        )
        assert {outcome.kind for outcome in plan.values()} == {"create"}


def _credit(name: str, identifier: str | None) -> ConnectorArtistCredit:
    return ConnectorArtistCredit(
        credited_name=name, connector_artist_identifier=identifier
    )


class TestCreditedArtists:
    def test_spotify_shaped_payload_yields_one_claim_per_credited_id(self):
        source = ArtistCreditSource(
            "t1", [_credit("Caribou", "sp-1"), _credit("Koushik", "sp-2")]
        )
        intake = credited_artists("spotify", [source])

        assert [(c.key, c.credited_name, c.identifier) for c in intake.claims] == [
            ("t1", "Caribou", "sp-1"),
            ("t1", "Koushik", "sp-2"),
        ]
        assert intake.identifiers == ["sp-1", "sp-2"]
        assert intake.names == {"sp-1": "Caribou", "sp-2": "Koushik"}

    def test_none_ids_and_various_artists_are_skipped(self):
        source = ArtistCreditSource(
            "t1", [_credit("Various Artists", None), _credit("Tycho", "sp-9")]
        )
        apple = ArtistCreditSource("t2", [_credit("Tycho", None)])
        intake = credited_artists("spotify", [source, apple])

        assert [(c.key, c.identifier) for c in intake.claims] == [("t1", "sp-9")]

    def test_a_various_artists_id_is_never_a_claim(self):
        source = ArtistCreditSource("t1", [_credit("Various", "sp-va")])
        assert credited_artists("spotify", [source]).claims == ()

    def test_a_name_keyed_connector_claims_nothing(self):
        source = ArtistCreditSource("a::b", [_credit("Bonobo", "Bonobo")])
        intake = credited_artists("lastfm", [source])

        assert intake.claims == ()
        assert intake.described(_stored("lastfm", "Bonobo")) == []

    def test_the_first_sighting_names_a_repeated_identifier(self):
        source = ArtistCreditSource(
            "t1", [_credit("Caribou", "sp-1"), _credit("caribou", "sp-1")]
        )
        intake = credited_artists("spotify", [source])

        assert intake.identifiers == ["sp-1"]
        assert intake.names == {"sp-1": "Caribou"}

    def test_described_files_each_identifier_under_its_stored_row_id(self):
        source = ArtistCreditSource(
            "t1", [_credit("Caribou", "sp-1"), _credit("Caribou", "sp-1")]
        )
        intake = credited_artists("spotify", [source])
        stored = _stored("spotify", "sp-1")

        (item,) = intake.described(stored)
        assert item.key == "sp-1"
        assert item.description == ArtistDescription(name="Caribou")
        assert item.strong_id == str(stored["sp-1"].id)
        assert item.name_key is None

    def test_an_identifier_without_a_stored_row_is_not_described(self):
        source = ArtistCreditSource("t1", [_credit("Caribou", "sp-1")])
        intake = credited_artists("spotify", [source])

        assert intake.described({}) == []


class TestMintIntake:
    """A credit already linked asks for no artist, whatever id a service gives it."""

    @staticmethod
    def _claimed(
        line_up: list[ArtistCredit], *credits: ConnectorArtistCredit
    ) -> list[str]:
        canonical = Track(title="Odessa", artists=line_up, user_id=TEST_USER_ID)
        intake = mint_intake(
            ArtistMintingPlan(),
            "tidal",
            [ArtistCreditSource("t1", credits)],
            {"t1": canonical},
        )
        return list(intake.identifiers)

    def test_only_the_unlinked_credit_is_claimed(self):
        assert self._claimed(
            [
                ArtistCredit(credited_name="Caribou", artist_id=uuid7()),
                ArtistCredit(credited_name="Koushik"),
            ],
            _credit("The Caribou", "td-1"),
            _credit("Koushik", "td-2"),
        ) == ["td-2"]

    def test_a_name_credited_twice_is_claimed_while_one_is_unlinked(self):
        assert self._claimed(
            [
                ArtistCredit(credited_name="Caribou", artist_id=uuid7()),
                ArtistCredit(credited_name="Caribou"),
            ],
            _credit("Caribou", "td-1"),
        ) == ["td-1"]

    def test_a_name_the_track_does_not_credit_is_not_claimed(self):
        """An artist minted for it would be one that no track joins."""
        assert self._claimed(
            [ArtistCredit("Caribou")],
            _credit("Caribou", "sp-1"),
            _credit("Guest", "sp-guest"),
        ) == ["sp-1"]

    def test_a_fully_linked_track_claims_nothing_under_any_spelling(self):
        assert (
            self._claimed(
                [ArtistCredit(credited_name="Caribou", artist_id=uuid7())],
                _credit("Daphni", "td-1"),
            )
            == []
        )

    def test_a_claim_leads_back_to_the_credit_it_fills(self):
        canonical = Track(
            title="Odessa", artists=[ArtistCredit("Caribou")], user_id=TEST_USER_ID
        )
        canonicals, artist_id = {"t1": canonical}, uuid7()
        intake = mint_intake(
            ArtistMintingPlan(),
            "tidal",
            [ArtistCreditSource("t1", [_credit("Caribou", "td-1")])],
            canonicals,
        )

        assert credit_links(intake, canonicals, {"td-1": artist_id}) == [
            (canonical.id, 0, artist_id)
        ]

    def test_a_connector_that_names_artists_by_string_mints_none(self):
        intake = mint_intake(
            ArtistMintingPlan(),
            "lastfm",
            [ArtistCreditSource("t1", [_credit("Caribou", "Caribou")])],
            {
                "t1": Track(
                    title="Odessa",
                    artists=[ArtistCredit("Caribou")],
                    user_id=TEST_USER_ID,
                )
            },
        )

        assert intake.claims == ()


class TestArtistWrites:
    def _intake_and_stored(self):
        source = ArtistCreditSource(
            "t1", [_credit("Caribou", "sp-1"), _credit("Koushik", "sp-2")]
        )
        return credited_artists("spotify", [source]), _stored("spotify", "sp-1", "sp-2")

    def test_creations_write_artists_mappings_and_credit_fills(self):
        intake, stored = self._intake_and_stored()
        canonical = Track(
            title="Odessa",
            artists=[
                ArtistCredit(credited_name="Caribou"),
                ArtistCredit(credited_name="Koushik"),
            ],
            user_id=TEST_USER_ID,
        )
        writes = _writes(intake, stored)

        assert [a.name for a in writes.entities] == ["Caribou", "Koushik"]
        caribou, koushik = writes.entities
        assert {a.user_id for a in writes.entities} == {TEST_USER_ID}
        # The model owns the number; this contract is the decision. A connector
        # artist id is identity-grade, so each row is priced at that level and
        # clears the auto-accept bar (85), and the row records the evidence score.
        priced = ("confidence", "confidence_evidence")
        assert [
            {k: v for k, v in row.items() if k not in priced}
            for row in writes.mapping_rows
        ] == [
            {
                "user_id": TEST_USER_ID,
                "artist_id": caribou.id,
                "connector_artist_id": stored["sp-1"].id,
                "connector_name": "spotify",
                "match_method": "direct",
                "origin": "automatic",
                "last_seen_at": NOW,
            },
            {
                "user_id": TEST_USER_ID,
                "artist_id": koushik.id,
                "connector_artist_id": stored["sp-2"].id,
                "connector_name": "spotify",
                "match_method": "direct",
                "origin": "automatic",
                "last_seen_at": NOW,
            },
        ]
        for row in writes.mapping_rows:
            evidence = row["confidence_evidence"]
            assert evidence["level"] == "connector_id"
            assert row["confidence"] >= 85
            assert evidence["final_score"] == row["confidence"]
        assert credit_links(intake, {"t1": canonical}, writes.owner_ids) == [
            (canonical.id, 0, caribou.id),
            (canonical.id, 1, koushik.id),
        ]
        assert writes.reused == ()

    def test_a_reuse_asserts_nothing_and_is_touched(self):
        intake, stored = self._intake_and_stored()
        owner = Artist(name="Caribou", user_id=TEST_USER_ID)
        canonical = Track(
            title="Odessa",
            artists=[ArtistCredit(credited_name="Caribou")],
            user_id=TEST_USER_ID,
        )
        writes = _writes(intake, stored, {stored["sp-1"].id: owner})

        assert [a.name for a in writes.entities] == ["Koushik"]
        assert len(writes.mapping_rows) == 1
        assert writes.reused == (owner.id,)
        # Caribou's credit fills from the owner; Koushik has no credit on
        # this canonical's line-up, so nothing is invented for it.
        assert credit_links(intake, {"t1": canonical}, writes.owner_ids) == [
            (canonical.id, 0, owner.id)
        ]

    def test_credits_fill_by_name_not_position_and_never_overwrite(self):
        intake, stored = self._intake_and_stored()
        held = uuid7()
        canonical = Track(
            title="Odessa",
            artists=[
                ArtistCredit(credited_name="Koushik"),
                ArtistCredit(credited_name="Caribou", artist_id=held),
            ],
            user_id=TEST_USER_ID,
        )
        writes = _writes(intake, stored)

        koushik = next(a for a in writes.entities if a.name == "Koushik")
        assert credit_links(intake, {"t1": canonical}, writes.owner_ids) == [
            (canonical.id, 0, koushik.id)
        ]

    def test_a_payload_without_a_canonical_fills_nothing(self):
        intake, stored = self._intake_and_stored()
        writes = _writes(intake, stored)

        assert len(writes.entities) == 2
        assert credit_links(intake, {}, writes.owner_ids) == []

    def test_what_fills_nothing_does_not_end_the_batch(self):
        """Neither a payload with no track, nor a credit that has its artist."""
        intake = credited_artists(
            "spotify",
            [
                ArtistCreditSource(key, [_credit("Koushik", "sp-2")])
                for key in ("gone", "t1")
            ],
        )
        canonical = Track(
            title="Odessa",
            artists=[
                ArtistCredit("Caribou", artist_id=uuid7()),
                ArtistCredit("Koushik"),
            ],
            user_id=TEST_USER_ID,
        )
        koushik = uuid7()

        assert credit_links(intake, {"t1": canonical}, {"sp-2": koushik}) == [
            (canonical.id, 1, koushik)
        ]

    @pytest.mark.parametrize(
        ("stored", "claimed", "filled"),
        [
            ([None, None], ["sp-1", "sp-2"], {0: "sp-1", 1: "sp-2"}),
            (["sp-1", None], ["sp-1", "sp-2"], {1: "sp-2"}),
            ([None, "sp-1"], ["sp-1", "sp-2"], {0: "sp-2"}),
            ([None, None], ["sp-1", "sp-1"], {0: "sp-1", 1: "sp-1"}),
            ([None], ["sp-1", "sp-2"], {0: "sp-1"}),
            # Another service has its own ids for both, in the same order.
            (["sp-1", None], ["td-1", "td-2"], {1: "td-2"}),
            ([None, None], ["without-an-artist", "sp-2"], {1: "sp-2"}),
        ],
    )
    def test_two_artists_with_one_name_on_a_song_each_get_a_credit(
        self, stored, claimed, filled
    ):
        ids = {i: UUID(int=n) for n, i in enumerate(("sp-1", "sp-2", "td-1", "td-2"))}
        canonical = Track(
            title="Odessa",
            artists=[
                ArtistCredit("Caribou", artist_id=None if i is None else ids[i])
                for i in stored
            ],
            user_id=TEST_USER_ID,
        )
        intake = credited_artists(
            "spotify",
            [ArtistCreditSource("t1", [_credit("Caribou", i) for i in claimed])],
        )

        assert credit_links(intake, {"t1": canonical}, ids) == [
            (canonical.id, position, ids[i]) for position, i in filled.items()
        ]

    def test_rows_are_ordered_by_what_they_lock_not_by_the_payload(self):
        """Two batches that name the same rows in any order lock them alike."""
        stored = _stored("spotify", "sp-1", "sp-2")
        low, high = (
            Track(
                title=title,
                artists=[
                    ArtistCredit(credited_name="Koushik"),
                    ArtistCredit(credited_name="Caribou"),
                ],
                user_id=TEST_USER_ID,
                id=UUID(int=number),
            )
            for number, title in ((1, "Odessa"), (2, "Sun"))
        )
        line_up = [_credit("Caribou", "sp-1"), _credit("Koushik", "sp-2")]
        lowest_id_first = sorted(record.id for record in stored.values())

        for credits in (line_up, line_up[::-1]):
            intake = credited_artists(
                "spotify",
                [
                    ArtistCreditSource("high", credits),
                    ArtistCreditSource("low", credits),
                ],
            )
            writes = _writes(intake, stored)
            links = credit_links(intake, {"high": high, "low": low}, writes.owner_ids)

            assert [
                row["connector_artist_id"] for row in writes.mapping_rows
            ] == lowest_id_first
            assert [(track_id, position) for track_id, position, _ in links] == [
                (low.id, 0),
                (low.id, 1),
                (high.id, 0),
                (high.id, 1),
            ]
