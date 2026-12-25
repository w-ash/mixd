"""The user's answers about two artists: what each one shows, and what undoes it.

The use case runs on a store in memory, so that a test can give several answers
and look at the groups after each one. The artists are A to E, and each has fewer
library songs than the one before.
"""

from collections.abc import Collection, Mapping
from uuid import UUID, uuid7

from attrs import evolve
from hypothesis import given, strategies as st
import pytest

from src.application.use_cases._shared.artist_groups import regroup
from src.application.use_cases.answer_same_artist import (
    AnswerSameArtistCommand,
    AnswerSameArtistUseCase,
)
from src.domain.exceptions import NotFoundError
from src.domain.matching.artist_groups import (
    ArtistAnswer,
    ArtistGroup,
    JoinableArtist,
    Pair,
    pair_of,
)
from tests.fixtures import TEST_USER_ID, make_mock_uow

A, B, C, D, E = IDS = [UUID(int=n) for n in range(1, 6)]


# One for all, because it takes longer to build than a test runs.
_UOW = make_mock_uow()


class MemoryGroups:
    """The tables behind the artist groups, for one user."""

    def __init__(self) -> None:
        self.artists = {i: JoinableArtist(i, None, 9 - n) for n, i in enumerate(IDS)}
        self.answers: dict[Pair, ArtistAnswer] = {}
        _UOW.get_artist_group_repository.return_value = self

    async def lock(self, *, user_id: str) -> None: ...

    async def get_groups(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> dict[UUID, ArtistGroup]:
        groups: dict[UUID, dict[UUID, str | None]] = {}
        for artist in self.artists.values():
            groups.setdefault(artist.lead_id or artist.id, {})[artist.id] = (
                artist.page_mbid
            )
        return {
            i: ArtistGroup(lead, pages)
            for lead, pages in groups.items()
            for i in pages
            if i in artist_ids
        }

    async def list_joinable(self, *, user_id: str) -> list[JoinableArtist]:
        return list(self.artists.values())

    async def find_credited_together(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> set[Pair]:
        return set()

    async def get_answers(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> list[ArtistAnswer]:
        return [a for p, a in self.answers.items() if set(p) & set(artist_ids)]

    async def save_answer(self, answer: ArtistAnswer, *, user_id: str) -> None:
        self.answers[answer.pair] = answer

    async def forget_answers(self, pairs: Collection[Pair], *, user_id: str) -> None:
        for pair in pairs:
            _ = self.answers.pop(pair, None)

    async def set_leads(
        self, leads: Mapping[UUID, UUID | None], *, user_id: str
    ) -> None:
        for artist_id, lead_id in leads.items():
            self.artists[artist_id] = evolve(self.artists[artist_id], lead_id=lead_id)

    async def learn(self, pages: Mapping[UUID, str]) -> None:
        """Let MusicBrainz say which artist some Spotify pages lead to."""
        for artist_id, mbid in pages.items():
            self.artists[artist_id] = evolve(self.artists[artist_id], page_mbid=mbid)
        await regroup(_UOW, user_id=TEST_USER_ID)

    async def say(self, artist_id: UUID, other_id: UUID, same: bool | None) -> UUID:
        """Answer as the artist page does, and give the lead of the first one."""
        result = await AnswerSameArtistUseCase().execute(
            AnswerSameArtistCommand(TEST_USER_ID, artist_id, other_id, same), _UOW
        )
        return result.lead_id

    @property
    def groups(self) -> list[set[UUID]]:
        """The groups of two or more, the one with the first lead first."""
        by_lead: dict[UUID, set[UUID]] = {}
        for artist in self.artists.values():
            by_lead.setdefault(artist.lead_id or artist.id, set()).add(artist.id)
        return [by_lead[lead] for lead in sorted(by_lead) if len(by_lead[lead]) > 1]


_histories = st.lists(
    st.tuples(st.sampled_from(IDS), st.sampled_from(IDS), st.booleans()).filter(
        lambda answer: answer[0] != answer[1]
    ),
    max_size=6,
)
_pages = st.dictionaries(st.sampled_from(IDS), st.sampled_from(["mb-1", "mb-2"]))


class TestAfterAnyHistory:
    @given(_pages, _histories, st.permutations(IDS))
    async def test_the_last_answer_holds_and_costs_nobody_else(
        self, pages, history, two
    ):
        """ "The same" shows both groups whole. "Different" parts the two, and
        nobody is left behind."""
        store = MemoryGroups()
        await store.learn(pages)
        for answer in history:
            _ = await store.say(*answer)
        one, other = two[:2]
        before = await store.get_groups([one, other], user_id=TEST_USER_ID)

        _ = await store.say(one, other, True)

        after = await store.get_groups([one, other], user_id=TEST_USER_ID)
        assert after[one] == after[other]
        assert after[one].ids >= before[one].ids | before[other].ids

        _ = await store.say(one, other, False)

        apart = await store.get_groups([one, other], user_id=TEST_USER_ID)
        assert not apart[one].ids & apart[other].ids
        assert apart[one].ids | apart[other].ids >= after[one].ids

    @given(_pages, _histories, st.permutations(IDS))
    async def test_a_join_that_is_taken_back_leaves_the_groups_as_they_were(
        self, pages, history, two
    ):
        store = MemoryGroups()
        await store.learn(pages)
        for answer in history:
            _ = await store.say(*answer)
        one, other = two[:2]
        before = store.groups
        found = await store.get_groups([one, other], user_id=TEST_USER_ID)
        across = {pair_of(a, b) for a in found[one].ids for b in found[other].ids}

        # An answer between the two groups is the user's to give again.
        if found[one] == found[other] or across & store.answers.keys():
            return
        _ = await store.say(one, other, True)
        _ = await store.say(one, other, None)

        assert store.groups == before


class TestTheSame:
    async def test_two_groups_become_one_under_the_artist_with_most_songs(self):
        store = MemoryGroups()
        _ = await store.say(C, D, True)

        assert await store.say(D, B, True) == B

        assert store.groups == [{B, C, D}]

    async def test_it_overrules_each_different_between_the_two_groups(self):
        """A is B, and D is not B. Now D is A, and B stays."""
        store = MemoryGroups()
        _ = await store.say(A, B, True)
        _ = await store.say(D, B, False)

        _ = await store.say(A, D, True)

        assert store.groups == [{A, B, D}]


class TestDifferent:
    async def test_the_artist_leaves_and_the_rest_stays(self):
        """C was joined to B, and B then to A, so no answer names A and C."""
        store = MemoryGroups()
        _ = await store.say(B, C, True)
        _ = await store.say(B, D, True)
        _ = await store.say(A, B, True)

        _ = await store.say(A, C, False)

        assert store.groups == [{A, B, D}]

    async def test_mixds_own_join_stays_undone(self):
        store = MemoryGroups()
        await store.learn({A: "mb-1", B: "mb-1", C: "mb-1"})
        _ = await store.say(D, E, True)
        assert store.groups == [{A, B, C}, {D, E}]

        _ = await store.say(A, B, False)
        _ = await store.say(D, E, True)

        assert store.groups == [{A, C}, {D, E}]


class TestNoAnswer:
    async def test_mixds_own_join_comes_back(self):
        store = MemoryGroups()
        await store.learn({A: "mb-1", B: "mb-1"})
        _ = await store.say(A, B, False)

        _ = await store.say(A, B, None)

        assert store.groups == [{A, B}]
        assert store.answers == {}

    async def test_it_forgets_each_different_between_the_two_groups(self):
        """The user said it about A and D. The page of A shows the lead of D, C."""
        store = MemoryGroups()
        _ = await store.say(C, D, True)
        _ = await store.say(A, D, False)
        await store.learn({A: "mb-1", C: "mb-1"})
        assert store.groups == [{C, D}]

        _ = await store.say(A, C, None)

        assert store.groups == [{A, C, D}]


class TestRefused:
    async def test_an_artist_that_is_not_the_users_is_not_found(self):
        store = MemoryGroups()

        for two in ((A, uuid7()), (uuid7(), A)):
            with pytest.raises(NotFoundError):
                _ = await store.say(*two, True)

        assert store.answers == {}

    async def test_one_artist_twice_is_no_question(self):
        with pytest.raises(ValueError, match="two artists"):
            _ = await MemoryGroups().say(A, A, True)
