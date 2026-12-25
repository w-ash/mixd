"""The user's answers about two artists: what each one shows, and what undoes it.

The use case runs on a store in memory, so that a test can give several answers
and look at the groups after each one. The artists are A to E, and each has fewer
library songs than the one before.
"""

from collections.abc import Collection, Mapping
from itertools import combinations, permutations
from uuid import UUID, uuid7

from attrs import evolve
from hypothesis import given, strategies as st
import pytest

from src.application.use_cases._shared.artist_groups import regroup
from src.application.use_cases.answer_same_artist import (
    AnswerSameArtistCommand,
    AnswerSameArtistUseCase,
    UndoSameArtistAnswerCommand,
    UndoSameArtistAnswerUseCase,
)
from src.domain.exceptions import NotFoundError
from src.domain.matching.artist_groups import (
    AnswerChanges,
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

    def __init__(self, songs: Collection[Pair] = ()) -> None:
        self.artists = {i: JoinableArtist(i, None, 9 - n) for n, i in enumerate(IDS)}
        self.answers: dict[Pair, ArtistAnswer] = {}
        # The pairs that one song credits both of.
        self.songs = set(songs)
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

    async def list_joinable(
        self, *, user_id: str, also: Collection[UUID] = ()
    ) -> list[JoinableArtist]:
        return list(self.artists.values())

    async def find_credited_together(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> set[Pair]:
        return self.songs

    async def get_answers(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> list[ArtistAnswer]:
        return [a for p, a in self.answers.items() if set(p) & set(artist_ids)]

    async def save_answers(
        self, answers: Collection[ArtistAnswer], *, user_id: str
    ) -> None:
        self.answers |= {answer.pair: answer for answer in answers}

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

    async def say(self, artist_id: UUID, other_id: UUID, same: bool) -> AnswerChanges:
        """Answer as the artist page does, and give what undoes it."""
        result = await AnswerSameArtistUseCase().execute(
            AnswerSameArtistCommand(TEST_USER_ID, artist_id, other_id, same), _UOW
        )
        return result.replaced

    async def undo(self, replaced: AnswerChanges) -> None:
        _ = await UndoSameArtistAnswerUseCase().execute(
            UndoSameArtistAnswerCommand(TEST_USER_ID, replaced), _UOW
        )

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
_songs = st.sets(st.sampled_from(list(combinations(IDS, 2))), max_size=3)


class TestAfterAnyHistory:
    @given(_pages, _songs, _histories, st.permutations(IDS))
    async def test_the_last_answer_holds_and_costs_nobody_else(
        self, pages, songs, history, two
    ):
        """ "The same" shows both groups whole. "Different" parts the two, and
        nobody is left behind."""
        store = MemoryGroups(songs)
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

    @given(_pages, _songs, _histories, st.permutations(IDS), st.booleans())
    async def test_an_undo_brings_back_every_group_and_every_answer(
        self, pages, songs, history, two, same
    ):
        store = MemoryGroups(songs)
        await store.learn(pages)
        for answer in history:
            _ = await store.say(*answer)
        artists, answers = dict(store.artists), dict(store.answers)

        await store.undo(await store.say(*two[:2], same))

        assert store.artists == artists
        assert store.answers == answers


class TestTheSame:
    async def test_two_groups_become_one_under_the_artist_with_most_songs(self):
        store = MemoryGroups()
        _ = await store.say(C, D, True)

        _ = await store.say(D, B, True)

        assert store.groups == [{B, C, D}]
        assert store.artists[B].lead_id is None

    async def test_it_overrules_each_different_between_the_two_groups(self):
        """A is B, and D is not B. Now D is A, and B stays."""
        store = MemoryGroups()
        _ = await store.say(A, B, True)
        _ = await store.say(D, B, False)

        _ = await store.say(A, D, True)

        assert store.groups == [{A, B, D}]
        assert store.answers.keys() == {(A, B), (A, D)}

    async def test_a_song_that_credits_both_costs_nobody_the_group(self):
        """MusicBrainz joined C to A. A song has C and B, and the user says that B
        is the same act as the two."""
        store = MemoryGroups(songs=[(B, C)])
        await store.learn({A: "mb-1", C: "mb-1"})

        _ = await store.say(A, B, True)

        assert store.groups == [{A, B, C}]


class TestDifferent:
    @pytest.mark.parametrize(("one", "other"), permutations((A, B, C), 2))
    async def test_only_the_other_leaves_whoever_has_more_songs(self, one, other):
        store = MemoryGroups()
        await store.learn({A: "mb-1", B: "mb-1", C: "mb-1"})

        _ = await store.say(one, other, False)

        assert store.groups == [{A, B, C} - {other}]

    async def test_it_holds_for_the_whole_group_when_a_proof_comes_later(self):
        """The user said it on the page of A and C, by the address of C."""
        store = MemoryGroups()
        await store.learn({A: "mb-1", C: "mb-1"})
        _ = await store.say(C, B, False)

        await store.learn({B: "mb-1"})

        assert store.groups == [{A, C}]

    async def test_the_artist_leaves_and_the_rest_stays(self):
        """C was joined last, and to B, so no answer names A and C."""
        store = MemoryGroups()
        _ = await store.say(A, B, True)
        _ = await store.say(B, D, True)
        _ = await store.say(B, C, True)

        _ = await store.say(A, C, False)

        assert store.groups == [{A, B, D}]

    async def test_one_that_came_with_the_artist_leaves_with_it_for_good(self):
        """D is C, and only so was it A. Later C and D part, and a proof comes."""
        store = MemoryGroups()
        _ = await store.say(A, C, True)
        _ = await store.say(C, D, True)

        _ = await store.say(A, C, False)
        assert store.groups == [{C, D}]

        _ = await store.say(C, D, False)
        await store.learn({A: "mb-1", D: "mb-1"})
        assert store.groups == []

    async def test_mixds_own_join_stays_undone(self):
        store = MemoryGroups()
        await store.learn({A: "mb-1", B: "mb-1", C: "mb-1"})
        _ = await store.say(D, E, True)
        assert store.groups == [{A, B, C}, {D, E}]

        _ = await store.say(A, B, False)
        _ = await store.say(D, E, True)

        assert store.groups == [{A, C}, {D, E}]


class TestUndo:
    async def test_mixds_own_join_comes_back(self):
        store = MemoryGroups()
        await store.learn({A: "mb-1", B: "mb-1"})

        await store.undo(await store.say(A, B, False))

        assert store.groups == [{A, B}]
        assert store.answers == {}

    async def test_an_answer_that_names_another_one_of_the_group_comes_back(self):
        """The page of A lists C, which the user joined to B. A song has both B and
        C, so the page that they share does not join them again."""
        store = MemoryGroups(songs=[(B, C)])
        _ = await store.say(A, B, True)
        _ = await store.say(B, C, True)
        await store.learn({B: "mb-1", C: "mb-1"})

        separated = await store.say(A, C, False)
        assert store.groups == [{A, B}]
        await store.undo(separated)

        assert store.groups == [{A, B, C}]


class TestRefused:
    async def test_an_artist_that_is_not_the_users_is_not_found(self):
        store = MemoryGroups()

        for two in ((A, uuid7()), (uuid7(), A)):
            with pytest.raises(NotFoundError):
                _ = await store.say(*two, True)

        with pytest.raises(NotFoundError):
            await store.undo({pair_of(A, uuid7()): None})

        assert store.answers == {}

    async def test_one_artist_twice_is_no_question(self):
        with pytest.raises(ValueError, match="two artists"):
            _ = await MemoryGroups().say(A, A, True)
