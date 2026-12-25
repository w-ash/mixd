"""Which artists are shown as one: what joins them, what keeps them apart, who leads.

The properties state what must hold for any answers and proofs. The examples are
the rules one by one. In them the artists are A to E, and each has fewer library
songs than the one before.
"""

from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from itertools import combinations, permutations
from uuid import UUID

from hypothesis import given, strategies as st
import pytest

from src.domain.matching.artist_groups import (
    ArtistAnswer,
    ArtistGroup,
    JoinableArtist,
    called_different,
    group_artists,
    group_without,
    joined_by,
    pair_of,
    set_apart_by,
    undecided,
)

A, B, C, D, E = IDS = [UUID(int=n) for n in range(1, 6)]
_FIRST = datetime(2026, 12, 1, tzinfo=UTC)


def _artists(ids: Sequence[UUID] = IDS, **pages: str) -> list[JoinableArtist]:
    """The artists, with the page that each one's letter names."""
    return [
        JoinableArtist(i, pages.get("ABCDE"[IDS.index(i)]), 100 - IDS.index(i))
        for i in ids
    ]


def _said(*answers: tuple[UUID, UUID, bool]) -> list[ArtistAnswer]:
    """The answers, each a day after the one before."""
    return [
        ArtistAnswer(pair_of(one, other), same, _FIRST + timedelta(days=day))
        for day, (one, other, same) in enumerate(answers)
    ]


def _groups(
    artists: Collection[JoinableArtist],
    answers: Iterable[ArtistAnswer] = (),
    together: Iterable[tuple[UUID, UUID]] = (),
) -> list[set[UUID]]:
    """The groups of two or more, the one with the first lead first."""
    by_lead: dict[UUID, set[UUID]] = {}
    for artist_id, lead_id in group_artists(artists, answers, together).items():
        by_lead.setdefault(lead_id, set()).add(artist_id)
    return [by_lead[lead] for lead in sorted(by_lead) if len(by_lead[lead]) > 1]


_PAIRS = list(combinations(IDS, 2))
_libraries = st.tuples(
    st.lists(
        st.builds(
            JoinableArtist,
            id=st.sampled_from(IDS),
            page_mbid=st.sampled_from([None, "mb-1", "mb-2"]),
            track_count=st.integers(0, 3),
        ),
        unique_by=lambda artist: artist.id,
    ),
    st.lists(
        st.builds(
            ArtistAnswer,
            pair=st.sampled_from(_PAIRS),
            same=st.booleans(),
            answered_at=st.integers(0, 3).map(lambda day: _FIRST + timedelta(days=day)),
        ),
        unique_by=lambda answer: answer.pair,
    ),
    st.lists(st.sampled_from(_PAIRS), unique=True),
)


class TestForAnyLibrary:
    @given(_libraries, st.randoms())
    def test_the_order_of_the_rows_changes_nothing(self, library, random):
        shuffled = [random.sample(rows, len(rows)) for rows in library]

        assert group_artists(*shuffled) == group_artists(*library)

    @given(_libraries)
    def test_a_lead_is_shown_as_itself(self, library):
        lead_of = group_artists(*library)

        assert lead_of.keys() == {artist.id for artist in library[0]}
        assert all(lead_of[lead] == lead for lead in lead_of.values())

    @given(_libraries)
    def test_mixd_alone_never_joins_two_pages_or_two_on_one_song(self, library):
        artists, _, together = library
        page = {artist.id: artist.page_mbid for artist in artists}

        lead_of = group_artists(artists, [], together)

        for one, other in combinations(sorted(lead_of), 2):
            if lead_of[one] == lead_of[other]:
                assert page[one] == page[other] is not None
                assert (one, other) not in together

    @given(_libraries)
    def test_the_newest_answer_always_holds(self, library):
        artists, answers, together = library
        lead_of = group_artists(artists, answers, together)
        known = [a for a in answers if set(a.pair) <= lead_of.keys()]

        for newest in known:
            if all(a.answered_at < newest.answered_at for a in known if a != newest):
                one, other = newest.pair
                assert (lead_of[one] == lead_of[other]) is newest.same


class TestAnswers:
    def test_the_same_joins_whatever_musicbrainz_and_the_songs_say(self):
        artists = _artists(A="mb-1", B="mb-2")

        assert _groups(artists, _said((A, B, True)), [(A, B)]) == [{A, B}]

    def test_a_chain_of_answers_makes_one_group(self):
        said = _said((A, B, True), (B, C, True), (C, D, True))

        assert _groups(_artists(), said) == [{A, B, C, D}]

    def test_answers_of_one_moment_give_one_result_in_any_order(self):
        """They cannot all hold: C is A, C is B, and A is not B."""
        said = [
            ArtistAnswer(pair, same, _FIRST)
            for pair, same in (((A, C), True), ((B, C), True), ((A, B), False))
        ]

        results = [_groups(_artists(), order) for order in permutations(said)]

        assert all(result == results[0] for result in results)

    def test_an_answer_that_goes_against_a_newer_one_is_passed_over(self):
        """Through C: A and B are different, so C can be only one of them."""
        said = _said((A, C, True), (A, B, False), (B, C, True))

        assert _groups(_artists(), said) == [{B, C}]

    def test_different_holds_against_the_whole_group(self):
        """B is A, and D is C. A and C are different, so D and B are too."""
        said = _said((B, D, True), (A, B, True), (C, D, True), (A, C, False))

        assert _groups(_artists(), said) == [{A, B}, {C, D}]

    def test_an_answer_about_an_artist_that_is_not_here_is_nothing(self):
        assert _groups(_artists([A, B]), _said((A, C, True), (B, D, False))) == []


class TestProof:
    def test_artists_whose_pages_lead_to_one_join(self):
        artists = _artists(A="mb-1", B="mb-2", C="mb-1", D="mb-2")

        assert _groups(artists) == [{A, C}, {B, D}]

    def test_different_wins_over_the_proof_also_through_another_artist(self):
        """A is B for the user, and B is not C. The pages of A and C agree."""
        said = _said((A, B, True), (B, C, False))

        assert _groups(_artists(A="mb-1", C="mb-1"), said) == [{A, B}]

    def test_a_song_that_credits_both_wins_over_the_proof_also_through_another(self):
        artists = _artists(A="mb-1", C="mb-1")
        said = _said((A, B, True))

        assert _groups(artists, said, [(C, B)]) == [{A, B}]

    def test_an_artist_that_two_can_have_goes_to_the_one_with_more_songs(self):
        artists = _artists([C, B, A], A="mb-1", B="mb-1", C="mb-1")

        assert _groups(artists, _said((A, B, False))) == [{A, C}]


class TestLead:
    @pytest.mark.parametrize(
        ("counts", "lead"),
        [({A: 1, B: 5, C: 2}, B), ({A: 5, B: 5, C: 1}, A)],
        ids=["most-songs", "oldest-of-equals"],
    )
    def test_the_lead_has_the_most_songs_then_the_oldest_id(self, counts, lead):
        artists = [JoinableArtist(i, "mb-1", counts[i]) for i in (C, B, A)]

        assert set(group_artists(artists, [], []).values()) == {lead}


class TestWhoStays:
    def test_the_rest_of_the_group_stays_together(self):
        said = _said((A, B, True), (A, C, True))

        assert group_without(C, A, _artists(), said, []) == {A, B}

    def test_one_that_came_with_the_leaver_goes_with_it(self):
        said = _said((A, C, True), (C, D, True))

        assert group_without(C, A, _artists(), said, []) == {A}

    def test_what_musicbrainz_joined_stays_too(self):
        said = _said((A, C, True))

        assert group_without(C, B, _artists(A="mb-1", B="mb-1"), said, []) == {A, B}

    def test_a_song_that_credits_two_keeps_them_apart_here_too(self):
        """Only C held A and B together: the pages agree, but a song has both."""
        artists = _artists(A="mb-1", B="mb-1")
        said = _said((A, C, True), (B, C, True))

        assert group_without(C, A, artists, said, [(A, B)]) == {A}


class TestJoinedBy:
    group = ArtistGroup(A, {A: "mb-1", B: "mb-1", C: None})

    def test_a_page_that_another_one_shares_is_musicbrainz(self):
        """What the user said about B and C does not make B the user's."""
        assert joined_by(B, self.group, _said((B, C, True))) == "musicbrainz"

    def test_an_answer_about_the_lead_is_the_user_also_with_a_proof(self):
        assert joined_by(B, self.group, _said((A, B, True))) == "user"

    def test_an_old_different_joins_nothing(self):
        assert joined_by(B, self.group, _said((A, B, False))) == "musicbrainz"

    def test_without_a_page_that_agrees_it_was_the_user(self):
        group = ArtistGroup(A, {A: "mb-1", B: "mb-2", C: None, D: None})

        assert joined_by(B, group, _said((B, C, True))) == "user"
        assert joined_by(C, group, _said((B, C, True))) == "user"


class TestSetApart:
    @pytest.mark.parametrize(
        ("pages", "other_pages", "by"),
        [
            ({A: "mb-1", B: None}, {C: "mb-2", D: None}, "musicbrainz"),
            ({A: "mb-1", B: None}, {C: None, D: None}, None),
            ({A: "mb-1", B: "mb-2"}, {C: "mb-2", D: None}, None),
        ],
        ids=["two-acts", "one-side-unknown", "one-page-agrees"],
    )
    def test_musicbrainz_tells_two_groups_apart_by_their_pages(
        self, pages, other_pages, by
    ):
        one, other = ArtistGroup(A, pages), ArtistGroup(C, other_pages)

        assert set_apart_by(one, other, _said((B, D, True))) == by
        assert set_apart_by(other, one, []) == by

    def test_the_user_does_with_an_answer_about_any_two_of_them(self):
        one = ArtistGroup(A, {A: "mb-1", B: None})
        other = ArtistGroup(C, {C: "mb-2", D: None})

        assert set_apart_by(one, other, _said((D, B, False))) == "user"
        assert set_apart_by(one, other, _said((A, E, False))) == "musicbrainz"


def test_the_user_called_different_only_what_is_outside_the_group():
    """An older answer about two of the group was overruled. "Same" is no part."""
    group = ArtistGroup(B, {A: None, B: None})
    said = _said(
        (A, B, False), (C, A, False), (B, D, False), (A, E, True), (D, E, False)
    )

    assert called_different(group, said) == {C, D}


def test_a_name_is_undecided_for_the_artists_that_can_be_one_act():
    """C is another act for the user. E has a page, and so does D."""
    groups = {
        A: ArtistGroup(A, {A: None}),
        B: ArtistGroup(B, {B: None}),
        C: ArtistGroup(C, {C: None}),
        D: ArtistGroup(D, {D: "mb-1"}),
        E: ArtistGroup(E, {E: "mb-2"}),
    }
    namesakes = {A: {B, C}, B: {A, C}, C: {A, B}, D: {E}, E: {D}}

    assert undecided(namesakes, groups, _said((A, C, False), (B, C, False))) == {A, B}
