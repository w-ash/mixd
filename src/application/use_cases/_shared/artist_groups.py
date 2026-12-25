"""Keep the artists that are shown as one in step with what decides them.

:mod:`src.domain.matching.artist_groups` has the rules. A group changes when the
user answers, when MusicBrainz says which artist a Spotify page belongs to, and
when songs come in: one can credit two of a group, or give it another lead.
"""

from collections.abc import Collection, Mapping
from uuid import UUID

from attrs import define

from src.domain.matching.artist_groups import group_artists, undecided
from src.domain.repositories.artist import ArtistProfile
from src.domain.repositories.uow import UnitOfWorkProtocol


async def regroup(uow: UnitOfWorkProtocol, *, user_id: str) -> None:
    """Compute the user's groups again, and write the artists that moved.

    The caller commits. The lock is held until then, so that two changes at one
    time both count.
    """
    groups = uow.get_artist_group_repository()
    await groups.lock(user_id=user_id)
    artists = await groups.list_joinable(user_id=user_id)
    if not artists:
        return
    ids = [artist.id for artist in artists]
    lead_of = group_artists(
        artists,
        await groups.get_answers(ids, user_id=user_id),
        await groups.find_credited_together(ids, user_id=user_id),
    )
    moved: dict[UUID, UUID | None] = {}
    for artist in artists:
        lead_id = lead_of[artist.id] if lead_of[artist.id] != artist.id else None
        if lead_id != artist.lead_id:
            moved[artist.id] = lead_id
    if moved:
        _ = await uow.get_artist_repository().lock(sorted(moved), user_id=user_id)
        await groups.set_leads(moved, user_id=user_id)


@define(frozen=True, slots=True)
class Namesakes:
    """The artists of the artist list that have the name of another artist.

    ``others`` has an entry only for an artist whose name one of the list has.
    ``profiles`` has every artist that was read, and ``favorited`` the favorites
    of them.
    """

    others: Mapping[UUID, frozenset[UUID]]
    profiles: Mapping[UUID, ArtistProfile]
    favorited: frozenset[UUID]


async def read_namesakes(
    uow: UnitOfWorkProtocol,
    artist_ids: Collection[UUID] | None = None,
    *,
    user_id: str,
    also: Collection[UUID] = (),
) -> Namesakes:
    """Find who shares a name with these artists, or in the whole library.

    An artist is in the list with a library song, or as a favorite. ``also`` are
    artists whose profile the caller needs in any case: one query reads them all.
    """
    artists = uow.get_artist_repository()
    favorites = uow.get_artist_favorite_repository()
    found = await artists.find_namesakes(artist_ids, user_id=user_id)
    ids = list(set(found).union(also, *found.values()))
    profiles = await artists.get_profiles(ids, user_id=user_id)
    favorited = await favorites.get_favorite_status_batch(ids, user_id=user_id)
    listed = favorited | {i for i, profile in profiles.items() if profile.track_count}
    return Namesakes(
        others={
            artist_id: others & listed
            for artist_id, others in found.items()
            if others & listed
        },
        profiles=profiles,
        favorited=frozenset(favorited),
    )


async def find_undecided(uow: UnitOfWorkProtocol, *, user_id: str) -> set[UUID]:
    """The library's artists that can be the same act as one with their name.

    Neither the user nor MusicBrainz said yet.
    """
    groups = uow.get_artist_group_repository()
    others = (await read_namesakes(uow, user_id=user_id)).others
    # An artist outside the library has others, but is none of theirs.
    listed = frozenset[UUID]().union(*others.values())
    namesakes = {i: others[i] for i in others if i in listed}
    group_of = await groups.get_groups(list(namesakes), user_id=user_id)
    answers = await groups.get_answers(
        [i for group in group_of.values() for i in group.ids], user_id=user_id
    )
    return undecided(namesakes, group_of, answers)
