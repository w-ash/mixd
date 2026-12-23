"""The resolution planner: every arm of "reuse, create, or ask a person".

Pure: the probes' answers are handed in as maps, and the outcomes are
asserted on directly. The track rules are exercised through
``plan_canonical_resolution`` so the arms are tested against the real
pricing, not a stub of it.
"""

from collections.abc import Hashable
from uuid import uuid7

from attrs import define, evolve

from src.config import create_matching_config
from src.domain.entities import ArtistCredit, Track
from src.domain.entities.track_mapping import MatchMethod
from src.domain.matching.artist_equivalence import ArtistEquivalence
from src.domain.matching.canonical_resolution import (
    Create,
    DeferToReview,
    Described,
    Outcome,
    Refusal,
    ResolutionEvidence,
    Reuse,
    TrackResolutionRules,
    plan_canonical_resolution,
    plan_resolution,
    price_reuse,
    suspect_review,
    track_name_key,
    undecided_name_pairs,
)
from src.domain.matching.recording_identity import (
    RecordingDescription,
    describe_track,
    identity_key,
)
from src.domain.matching.types import MatchZone
from tests.fixtures import TEST_USER_ID

CONFIG = create_matching_config()
ISRC = "GBEXH1900012"


def _described(
    key: str,
    *,
    title: str = "Ibrik",
    artist: str = "Bonobo",
    duration_ms: int | None = 245_733,
    isrc: str | None = None,
) -> Described[str, RecordingDescription]:
    description = RecordingDescription(title, artist, duration_ms)
    return Described(
        key=key,
        description=description,
        strong_id=isrc,
        name_key=track_name_key(description),
    )


def _canonical(
    *,
    title: str = "Ibrik",
    artist: str = "Bonobo",
    duration_ms: int | None = 245_733,
    isrc: str | None = None,
) -> Track:
    return Track(
        title=title,
        artists=[ArtistCredit(credited_name=artist)],
        duration_ms=duration_ms,
        isrc=isrc,
        user_id=TEST_USER_ID,
    )


def _by_name(*owners: Track) -> dict[Hashable, list[Track]]:
    buckets: dict[Hashable, list[Track]] = {}
    for owner in owners:
        buckets.setdefault(identity_key(describe_track(owner)), []).append(owner)
    return buckets


def _plan(
    *items: Described[str, RecordingDescription],
    isrc_owners: dict[str, Track] | None = None,
    name_owners: dict[Hashable, list[Track]] | None = None,
    held_owners: dict[str, Track] | None = None,
) -> dict[str, Outcome[str, Track]]:
    return plan_canonical_resolution(
        list(items),
        isrc_owners=isrc_owners or {},
        name_owners=name_owners or {},
        config=CONFIG,
        held_owners=held_owners,
    )


class TestStrongIdOwners:
    def test_a_trustworthy_isrc_owner_is_reused(self):
        owner = _canonical(isrc=ISRC)

        (outcome,) = _plan(
            _described("a", isrc=ISRC), isrc_owners={ISRC: owner}
        ).values()

        assert isinstance(outcome, Reuse)
        assert outcome.canonical is owner
        assert outcome.leader is None
        assert outcome.evidence.method == "isrc_match"
        assert outcome.evidence.zone == "accept"

    def test_a_missing_duration_still_lets_the_isrc_decide(self):
        """No cross-check available: the ISRC's own assertion stands."""
        owner = _canonical(isrc=ISRC, duration_ms=None)

        (outcome,) = _plan(
            _described("a", isrc=ISRC), isrc_owners={ISRC: owner}
        ).values()

        assert isinstance(outcome, Reuse)
        assert outcome.canonical is owner

    def test_a_suspect_collision_defers_to_review_and_withholds_the_isrc(self):
        owner = _canonical(isrc=ISRC, duration_ms=200_000)

        (outcome,) = _plan(
            _described("a", isrc=ISRC, duration_ms=215_000),
            isrc_owners={ISRC: owner},
        ).values()

        assert isinstance(outcome, DeferToReview)
        assert outcome.owner is owner
        assert outcome.review.method == "isrc_suspect"
        assert outcome.review.zone == "review"
        assert outcome.create.strong_id is None
        assert outcome.create.evidence.method == "direct"

    def test_a_suspect_collision_is_never_folded_onto_a_name_match(self):
        """The review exists to put the question in front of a person; a
        name match must not settle it by the back door."""
        owner = _canonical(isrc=ISRC, duration_ms=200_000)
        twin = _canonical(duration_ms=215_000)

        (outcome,) = _plan(
            _described("a", isrc=ISRC, duration_ms=215_000),
            isrc_owners={ISRC: owner},
            name_owners=_by_name(twin),
        ).values()

        assert isinstance(outcome, DeferToReview)

    def test_the_review_names_the_owner_and_the_connector_track(self):
        owner = _canonical(isrc=ISRC, duration_ms=200_000)
        (outcome,) = _plan(
            _described("a", isrc=ISRC, duration_ms=215_000),
            isrc_owners={ISRC: owner},
        ).values()
        assert isinstance(outcome, DeferToReview)
        connector_track_id = uuid7()

        review = suspect_review(
            outcome.owner,
            outcome.review,
            connector="spotify",
            connector_track_id=connector_track_id,
            user_id="u",
        )

        assert review.track_id == owner.id
        assert review.connector_name == "spotify"
        assert review.connector_track_id == connector_track_id
        assert review.match_method == "isrc_suspect"
        assert review.user_id == "u"
        # The review shows the collision's price, not a constant.
        assert review.confidence == outcome.review.confidence
        assert review.match_weight == outcome.review.match_weight
        assert review.confidence_evidence == outcome.review.evidence
        assert review.confidence_evidence is not None
        assert review.confidence_evidence["isrc_suspect"] is True


class TestStrongIdsInsideOneBatch:
    def test_a_later_twin_folds_onto_the_batch_leader(self):
        plan = _plan(_described("a", isrc=ISRC), _described("b", isrc=ISRC))

        assert isinstance(plan["a"], Create)
        assert plan["a"].strong_id == ISRC
        assert isinstance(plan["b"], Reuse)
        assert plan["b"].leader == "a"
        assert plan["b"].canonical is None
        assert plan["b"].evidence.method == "isrc_match"

    def test_a_suspect_in_batch_claim_creates_without_the_id_and_names_the_leader(
        self,
    ):
        """The leader is not persisted yet, so the planner cannot build the
        review itself; it names the leader and prices the collision so the
        caller can, once the leader has a row."""
        plan = _plan(
            _described("a", isrc=ISRC, duration_ms=200_000),
            _described("b", isrc=ISRC, duration_ms=215_000),
        )

        assert isinstance(plan["b"], Create)
        assert plan["b"].strong_id is None
        assert plan["b"].contest is not None
        assert plan["b"].contest.leader == "a"
        assert plan["b"].contest.evidence.method == "isrc_suspect"
        assert plan["b"].contest.evidence.zone == "review"

    def test_an_uncontested_creation_names_no_leader(self):
        (outcome,) = _plan(_described("a", isrc=ISRC)).values()

        assert isinstance(outcome, Create)
        assert outcome.contest is None
        assert outcome.depends_on is None

    def test_the_contest_review_names_the_leader_and_the_connector_track(self):
        plan = _plan(
            _described("a", isrc=ISRC, duration_ms=200_000),
            _described("b", isrc=ISRC, duration_ms=215_000),
        )
        contested = plan["b"]
        assert isinstance(contested, Create)
        assert contested.contest is not None
        assert contested.depends_on == "a"
        leader = _canonical(isrc=ISRC, duration_ms=200_000)
        connector_track_id = uuid7()

        review = suspect_review(
            leader,
            contested.contest.evidence,
            connector="spotify",
            connector_track_id=connector_track_id,
            user_id="u",
        )

        assert review.track_id == leader.id
        assert review.connector_name == "spotify"
        assert review.connector_track_id == connector_track_id
        assert review.match_method == "isrc_suspect"
        assert review.confidence == contested.contest.evidence.confidence
        assert review.match_weight == contested.contest.evidence.match_weight
        assert review.user_id == "u"

    def test_a_deferred_creation_is_not_a_leader(self):
        owner = _canonical(isrc=ISRC, duration_ms=200_000)

        plan = _plan(
            _described("a", isrc=ISRC, duration_ms=215_000),
            _described("b", duration_ms=215_000),
            isrc_owners={ISRC: owner},
        )

        assert isinstance(plan["a"], DeferToReview)
        assert isinstance(plan["b"], Create)

    def test_a_contested_creation_is_not_a_leader(self):
        """The batch twin of a contested creation creates on its own.

        "a" claims the ISRC; "b" collides with it as a suspect and is
        created without the id, its review pending against "a". Folding
        "c" — the same recording as "b", no ISRC of its own — onto "b"
        would settle that review by the back door.
        """
        plan = _plan(
            _described("a", isrc=ISRC, duration_ms=200_000),
            _described("b", isrc=ISRC, duration_ms=260_000),
            _described("c", duration_ms=260_000),
        )

        contested = plan["b"]
        assert isinstance(contested, Create)
        assert contested.contest is not None
        assert isinstance(plan["c"], Create)


class TestNameOwners:
    def test_a_remaster_with_its_own_isrc_reuses_the_original(self):
        original = _canonical(isrc=ISRC)

        (outcome,) = _plan(
            _described("a", isrc="USA2B2056087"), name_owners=_by_name(original)
        ).values()

        assert isinstance(outcome, Reuse)
        assert outcome.canonical is original
        assert outcome.evidence.method == "canonical_reuse"
        assert outcome.evidence.zone == "accept"

    def test_a_different_length_keeps_its_own_canonical(self):
        original = _canonical(duration_ms=235_400)

        (outcome,) = _plan(
            _described("a", duration_ms=138_213), name_owners=_by_name(original)
        ).values()

        assert isinstance(outcome, Create)
        assert outcome.refusal is None

    def test_an_unknown_length_is_never_reused_on_names_alone(self):
        original = _canonical(duration_ms=None)

        (outcome,) = _plan(_described("a"), name_owners=_by_name(original)).values()

        assert isinstance(outcome, Create)

    def test_a_blank_artist_cannot_be_compared_and_creates(self):
        original = _canonical()

        (outcome,) = _plan(
            _described("a", artist=""), name_owners=_by_name(original)
        ).values()

        assert isinstance(outcome, Create)
        assert outcome.evidence.method == "direct"

    def test_a_creation_keeps_its_uncontested_isrc(self):
        (outcome,) = _plan(_described("a", isrc=ISRC)).values()

        assert isinstance(outcome, Create)
        assert outcome.strong_id == ISRC
        assert outcome.evidence.zone == "accept"
        # The mapping stores the score, so it must be one that the zone allows.
        assert outcome.evidence.confidence >= 85


class TestNameLeaders:
    def test_two_pressings_in_one_batch_share_the_first_ones_canonical(self):
        plan = _plan(_described("a", isrc=ISRC), _described("b", isrc="USA2B2056087"))

        assert isinstance(plan["a"], Create)
        assert isinstance(plan["b"], Reuse)
        assert plan["b"].leader == "a"
        assert plan["b"].evidence.method == "canonical_reuse"

    def test_two_masters_of_different_lengths_each_keep_their_canonical(self):
        plan = _plan(
            _described("a", duration_ms=448_200), _described("b", duration_ms=216_000)
        )

        assert isinstance(plan["a"], Create)
        assert isinstance(plan["b"], Create)

    def test_a_bucket_holds_one_leader_per_recording(self):
        """A longer master leads for its own twins, not the first creation."""
        plan = _plan(
            _described("short", duration_ms=257_213),
            _described("long", duration_ms=285_506),
            _described("long_twin", duration_ms=285_900),
            _described("short_twin", duration_ms=257_500),
        )

        assert isinstance(plan["long"], Create)
        assert isinstance(plan["long_twin"], Reuse)
        assert plan["long_twin"].leader == "long"
        assert isinstance(plan["short_twin"], Reuse)
        assert plan["short_twin"].leader == "short"


class TestNamesMayNotDecide:
    def test_a_strong_id_still_decides_and_names_never_do(self):
        original = _canonical(isrc=ISRC)
        relink = Described(
            key="relinked",
            description=RecordingDescription("Ibrik", "Bonobo", 245_733),
            strong_id="USA2B2056087",
            name_key=None,
        )

        plan = _plan(_described("leader", isrc="USA2B2056087"), relink)

        # Folds onto the batch leader by strong id.
        assert isinstance(plan["relinked"], Reuse)
        assert plan["relinked"].leader == "leader"
        assert plan["relinked"].evidence.method == "isrc_match"

        # With no strong-id leader it creates past the name owner...
        unclaimed = evolve(relink, strong_id=None)
        (alone,) = _plan(unclaimed, name_owners=_by_name(original)).values()
        assert isinstance(alone, Create)
        assert alone.refusal is None

        # ...and never leads the bucket for a twin that follows it.
        plan = _plan(unclaimed, _described("twin"))
        assert isinstance(plan["twin"], Create)

    def test_the_first_creation_leads_the_bucket_for_every_later_twin(self):
        plan = _plan(_described("a"), _described("b"), _described("c"))

        assert isinstance(plan["b"], Reuse)
        assert plan["b"].leader == "a"
        assert isinstance(plan["c"], Reuse)
        assert plan["c"].leader == "a"


@define(frozen=True, slots=True)
class _NameRules:
    """Entity-generic check: rules over bare strings, pricing by a table.

    ``prices`` maps a candidate to the confidence ``same`` returns for it;
    a candidate absent from the table fails the gate. The planner never
    looks past the ``ResolutionRules`` surface, so this is the artist and
    album instantiation in miniature.
    """

    prices: dict[str, int]

    def describe(self, entity: str) -> str:
        return entity

    def strong_match(
        self, description: str, owner: str
    ) -> tuple[ResolutionEvidence, bool]:
        return self._priced("isrc_match", 100), description != owner

    def same(self, description: str, candidate: str) -> ResolutionEvidence | None:
        confidence = self.prices.get(candidate)
        if confidence is None:
            return None
        return self._priced("canonical_reuse", confidence)

    def creation(self, description: str) -> ResolutionEvidence:
        return self._priced("direct", 100)

    @staticmethod
    def _priced(method: MatchMethod, confidence: int) -> ResolutionEvidence:
        zone: MatchZone = "accept" if confidence >= 85 else "review"
        return ResolutionEvidence(method, confidence, zone, 0.0)


class TestRefusals:
    def test_a_priced_but_unaccepted_candidate_is_recorded_on_the_creation(self):
        outcomes = plan_resolution(
            [Described(key="k", description="Ibrik", name_key="ibrik")],
            strong_owners={},
            name_owners={"ibrik": ["IBRIK", "Ibrik"]},
            rules=_NameRules(prices={"IBRIK": 60, "Ibrik": 70}),
        )

        outcome = outcomes["k"]
        assert isinstance(outcome, Create)
        # The first refusal is kept, not the best or the last.
        assert outcome.refusal is not None
        assert outcome.refusal.candidate == "IBRIK"
        assert outcome.refusal.evidence.confidence == 60
        assert outcome.refusal.evidence.zone == "review"

    def test_the_first_accepted_candidate_wins_over_a_later_one(self):
        outcomes = plan_resolution(
            [Described(key="k", description="Ibrik", name_key="ibrik")],
            strong_owners={},
            name_owners={"ibrik": ["IBRIK", "Ibrik"]},
            rules=_NameRules(prices={"IBRIK": 60, "Ibrik": 90}),
        )

        outcome = outcomes["k"]
        assert isinstance(outcome, Reuse)
        assert outcome.canonical == "Ibrik"

    def test_a_fold_onto_a_batch_leader_carries_no_refusal(self):
        """Two descriptions, one persisted near-miss: the first creates and
        records the refusal; the second folds onto the first. A consumer
        that wants one refusal per description prices each with
        ``price_reuse`` instead."""
        outcomes = plan_resolution(
            [
                Described(key="a", description="Ibrik", name_key="ibrik"),
                Described(key="b", description="Ibrik", name_key="ibrik"),
            ],
            strong_owners={},
            name_owners={"ibrik": ["IBRIK"]},
            rules=_NameRules(prices={"IBRIK": 60, "Ibrik": 90}),
        )

        first, second = outcomes["a"], outcomes["b"]
        assert isinstance(first, Create)
        assert first.refusal is not None
        assert first.refusal.candidate == "IBRIK"
        assert isinstance(second, Reuse)
        assert second.leader == "a"
        assert second.depends_on == "a"

    def test_price_reuse_records_a_refusal_per_description(self):
        """Priced independently, each description sees the same near-miss."""
        rules = _NameRules(prices={"IBRIK": 60, "Ibrik": 90})

        priced = [price_reuse("Ibrik", ["IBRIK"], rules) for _ in ("a", "b")]

        assert all(isinstance(item, Refusal) for item in priced)
        assert [item.candidate for item in priced if isinstance(item, Refusal)] == [
            "IBRIK",
            "IBRIK",
        ]

    def test_price_reuse_accepts_the_first_accepted_candidate(self):
        rules = _NameRules(prices={"IBRIK": 60, "Ibrik": 90})

        priced = price_reuse("Ibrik", ["IBRIK", "Ibrik"], rules)

        assert isinstance(priced, Reuse)
        assert priced.canonical == "Ibrik"

    def test_a_gated_out_candidate_leaves_no_refusal(self):
        outcomes = plan_resolution(
            [Described(key="k", description="Ibrik", name_key="ibrik")],
            strong_owners={},
            name_owners={"ibrik": ["IBRIK"]},
            rules=_NameRules(prices={}),
        )

        outcome = outcomes["k"]
        assert isinstance(outcome, Create)
        assert outcome.refusal is None
        assert price_reuse("Ibrik", ["IBRIK"], _NameRules(prices={})) is None

    def test_names_alone_prices_a_low_title_similarity_as_a_refusal(self):
        """The model saturates on the artist alone, so the candidate is
        priced high and refused — recorded, not dropped."""
        rules = TrackResolutionRules(CONFIG, names_alone=True)

        evidence = rules.same(
            RecordingDescription("Ibrik", "Bonobo"),
            RecordingDescription("Kerala", "Bonobo"),
        )

        assert evidence is not None
        assert evidence.zone == "reject"
        assert evidence.evidence is not None
        assert evidence.evidence["title_similarity"] < CONFIG.high_similarity_threshold

    def test_names_alone_prices_on_names_when_no_duration_is_known(self):
        """The recording gate would refuse an unknown length; the identifier
        probe (Last.fm carries no duration) prices the names instead."""
        rules = TrackResolutionRules(CONFIG, names_alone=True)

        evidence = rules.same(
            RecordingDescription("Ibrik", "Bonobo"),
            RecordingDescription("Ibrik", "Bonobo"),
        )

        assert evidence is not None
        assert evidence.method == "canonical_reuse"
        assert evidence.zone == "accept"


class TestArtistAliases:
    def test_a_candidate_credited_under_an_alias_prices_as_the_same_name(self):
        """The rules' alias groups reach the name price: a scrobble credited
        "TEED" prices against the library's full-name credit exactly as
        against a "TEED" credit.

        Catches rules that price without their groups, or with none: the
        artist then scores by fuzzy ratio, and the recorded evidence and
        confidence read as an artist mismatch.
        """
        rules = TrackResolutionRules(
            CONFIG,
            names_alone=True,
            artist_equivalence=ArtistEquivalence.from_groups([
                ["TEED", "Totally Enormous Extinct Dinosaurs"]
            ]),
        )
        scrobble = RecordingDescription("Garden", "TEED")

        aliased = rules.same(
            scrobble,
            RecordingDescription("Garden", "Totally Enormous Extinct Dinosaurs"),
        )
        same_name = rules.same(scrobble, RecordingDescription("Garden", "TEED"))

        assert aliased is not None
        assert aliased.evidence is not None
        assert aliased.evidence["artist_similarity"] == 1.0
        assert aliased == same_name


class TestOutcomeInvariants:
    def test_a_reuse_names_exactly_one_target(self):
        evidence = TrackResolutionRules(CONFIG).creation(
            RecordingDescription("Ibrik", "Bonobo")
        )
        try:
            _ = Reuse[str, Track](evidence=evidence)
        except ValueError:
            pass
        else:
            raise AssertionError("a Reuse with neither canonical nor leader")

    def test_a_deferred_creation_must_withhold_the_id(self):
        rules = TrackResolutionRules(CONFIG)
        owner = _canonical(isrc=ISRC)
        evidence = rules.creation(RecordingDescription("Ibrik", "Bonobo"))
        try:
            _ = DeferToReview(
                owner=owner,
                review=evidence,
                create=Create(strong_id=ISRC, evidence=evidence),
            )
        except ValueError:
            pass
        else:
            raise AssertionError("a deferred creation claimed the contested id")


class TestHeldOwners:
    """An entity already holding the item's key: the provider's own
    assertion of identity, which outranks the strong id."""

    def test_a_held_owner_is_reused_before_a_differing_isrc_owner(self):
        held = _canonical(title="Angel", artist="Massive Attack")
        isrc_owner = _canonical(isrc=ISRC)

        (outcome,) = _plan(
            _described("a", isrc=ISRC),
            isrc_owners={ISRC: isrc_owner},
            held_owners={"a": held},
        ).values()

        assert isinstance(outcome, Reuse)
        assert outcome.canonical is held
        assert outcome.evidence.method == "direct"

    def test_a_held_key_asks_the_name_probe_nothing(self):
        described = [_described("a"), _described("b", title="Ibrik II")]

        pairs = undecided_name_pairs(
            described, strong_owners={}, held_owners={"a": _canonical()}
        )

        assert pairs == [("Ibrik II", "Bonobo")]
