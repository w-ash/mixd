"""Which of a user's artists are shown as one.

A service can give one act two ids, and two acts can have one name. Each id makes
an artist of its own, and it stays one. What the user sees as one act is a group:
each artist is shown with one artist of the group, its lead.

A group is computed, never edited. It follows from what the user answered about
two artists, and from the MusicBrainz artist that their Spotify pages lead to. To
take back a join, one answer changes and the groups are computed again. Nothing
else has to be put back.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence, Set as AbstractSet
from datetime import datetime
from itertools import combinations, starmap
from typing import Literal
from uuid import UUID

from attrs import define

type Pair = tuple[UUID, UUID]

# Who says that two artists are the same act, or that they are not.
type DecidedBy = Literal["user", "musicbrainz"]


def pair_of(one: UUID, other: UUID) -> Pair:
    """Two artists in the one order that a pair is stored in."""
    return (one, other) if one < other else (other, one)


@define(frozen=True, slots=True)
class ArtistAnswer:
    """What the user said about two artists: the same act, or two acts."""

    pair: Pair
    same: bool
    answered_at: datetime


@define(frozen=True, slots=True)
class JoinableArtist:
    """An artist as the grouping sees it.

    ``page_mbid`` is the one MusicBrainz artist that all its Spotify pages lead
    to. ``track_count`` is the library songs that credit this artist itself.
    """

    id: UUID
    page_mbid: str | None
    track_count: int
    lead_id: UUID | None = None


@define(frozen=True, slots=True)
class ArtistGroup:
    """The artists that are shown as one, each with its ``page_mbid``."""

    lead_id: UUID
    pages: Mapping[UUID, str | None]

    @property
    def ids(self) -> AbstractSet[UUID]:
        """Every artist of the group, the lead too."""
        return self.pages.keys()


def group_artists(
    artists: Collection[JoinableArtist],
    answers: Iterable[ArtistAnswer],
    credited_together: Iterable[Pair],
) -> dict[UUID, UUID]:
    """The lead of each artist. A lead, and an artist by itself, is its own.

    The user's answers come first, the newest before the older ones. An answer
    that contradicts a newer one is passed over. Then artists whose pages lead to
    one MusicBrainz artist join, unless the user called them different or a song
    credits both. "Different" and a shared song hold between whole groups, not
    only between the two artists that they name.

    The lead has the most library songs, and of equals the oldest id.
    """
    rank = {artist.id: (-artist.track_count, artist.id) for artist in artists}
    group_of = {artist.id: {artist.id} for artist in artists}
    apart: set[Pair] = set()

    def join_unless_apart(one: UUID, other: UUID) -> None:
        if any(pair_of(a, b) in apart for a in group_of[one] for b in group_of[other]):
            return
        joined = group_of[one] | group_of[other]
        group_of.update(dict.fromkeys(joined, joined))

    for answer in sorted(answers, key=lambda a: (a.answered_at, a.pair), reverse=True):
        if not rank.keys() >= set(answer.pair):
            continue
        if answer.same:
            join_unless_apart(*answer.pair)
        else:
            apart.add(answer.pair)

    apart.update(starmap(pair_of, credited_together))
    on_page: defaultdict[str, list[UUID]] = defaultdict(list)
    for artist in sorted(artists, key=lambda a: rank[a.id]):
        if artist.page_mbid is not None:
            on_page[artist.page_mbid].append(artist.id)
    for ids in on_page.values():
        for one, other in combinations(ids, 2):
            join_unless_apart(one, other)

    return {
        artist_id: min(group, key=lambda i: rank[i])
        for artist_id, group in group_of.items()
    }


def group_without(
    leaver: UUID,
    lead: UUID,
    artists: Collection[JoinableArtist],
    answers: Iterable[ArtistAnswer],
    credited_together: Iterable[Pair],
) -> set[UUID]:
    """Who is still shown with ``lead`` when ``leaver`` is not there.

    When the user takes an artist out of a group, its "same" answers with these
    must go: one of them would take that artist along. An artist that is in the
    group only through the one that leaves goes with it.
    """
    lead_of = group_artists(
        [artist for artist in artists if artist.id != leaver],
        answers,
        credited_together,
    )
    return {i for i, its_lead in lead_of.items() if its_lead == lead_of[lead]}


def joined_by(
    member: UUID, group: ArtistGroup, answers: Iterable[ArtistAnswer]
) -> DecidedBy:
    """Who joined a member to its group.

    The user, when an answer names the member and the lead. Else MusicBrainz,
    when the member's pages lead to the artist of another one in the group.
    """
    with_lead = pair_of(member, group.lead_id)
    if any(answer.same and answer.pair == with_lead for answer in answers):
        return "user"
    page = group.pages[member]
    others = {mbid for artist_id, mbid in group.pages.items() if artist_id != member}
    return "musicbrainz" if page is not None and page in others else "user"


def set_apart_by(
    one: ArtistGroup, other: ArtistGroup, answers: Iterable[ArtistAnswer]
) -> DecidedBy | None:
    """Who says that two groups are different acts; None when nobody does.

    MusicBrainz does when the pages of both lead somewhere, and never to the same
    artist.
    """
    across = {pair_of(a, b) for a in one.ids for b in other.ids}
    if any(not answer.same and answer.pair in across for answer in answers):
        return "user"
    pages, other_pages = (
        {mbid for mbid in group.pages.values() if mbid is not None}
        for group in (one, other)
    )
    if pages and other_pages and pages.isdisjoint(other_pages):
        return "musicbrainz"
    return None


def called_different(group: ArtistGroup, answers: Iterable[ArtistAnswer]) -> set[UUID]:
    """The artists outside a group that the user called different from one in it."""
    return {
        artist_id
        for answer in answers
        if not answer.same and not group.ids.isdisjoint(answer.pair)
        for artist_id in answer.pair
        if artist_id not in group.ids
    }


def undecided(
    namesakes: Mapping[UUID, Iterable[UUID]],
    groups: Mapping[UUID, ArtistGroup],
    answers: Sequence[ArtistAnswer],
) -> set[UUID]:
    """The artists that share a name with one that can be the same act.

    ``namesakes`` gives the others that have an artist's name. All of them are
    leads, and ``groups`` has the group of each.
    """
    return {
        lead
        for lead, others in namesakes.items()
        if any(
            set_apart_by(groups[lead], groups[other], answers) is None
            for other in others
        )
    }


__all__ = [
    "ArtistAnswer",
    "ArtistGroup",
    "DecidedBy",
    "JoinableArtist",
    "Pair",
    "called_different",
    "group_artists",
    "group_without",
    "joined_by",
    "pair_of",
    "set_apart_by",
    "undecided",
]
