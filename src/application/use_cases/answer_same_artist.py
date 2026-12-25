"""Use case for the user's answer about two artists: the same act, or two acts.

The answer is stored, and what is shown as one follows from it
(:mod:`src.domain.matching.artist_groups`). No answer is an answer too: it takes
back what the user said, and MusicBrainz alone decides again.

Each artist stands for the group that it is shown in. So an answer also forgets
the older ones that it goes against:

- "The same" and "no answer" about two groups: each "different" between them.
- "Different" about two artists that are shown as one: ``other_id`` leaves the
  group. Its "same" answers with those that stay go, because one of them would
  take that artist along.
"""

from datetime import UTC, datetime
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.artist_groups import regroup
from src.domain.exceptions import NotFoundError
from src.domain.matching.artist_groups import (
    ArtistAnswer,
    ArtistGroup,
    Pair,
    group_without,
    pair_of,
)
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class AnswerSameArtistCommand:
    """What the user says. ``same`` is None to take the answer back."""

    user_id: str
    artist_id: UUID
    other_id: UUID
    same: bool | None


@define(frozen=True, slots=True)
class AnswerSameArtistResult:
    """The artist that ``artist_id`` is shown as now."""

    lead_id: UUID


@define(slots=True)
class AnswerSameArtistUseCase:
    """Store, change or take back one answer, and group the artists again."""

    async def execute(
        self, command: AnswerSameArtistCommand, uow: UnitOfWorkProtocol
    ) -> AnswerSameArtistResult:
        """Write the answer.

        Raises:
            ValueError: Both ids are one artist.
            NotFoundError: An artist does not exist, or belongs to another user.
        """
        user_id, asked = command.user_id, (command.artist_id, command.other_id)
        if command.artist_id == command.other_id:
            raise ValueError("An answer is about two artists, not one")
        async with uow:
            groups = uow.get_artist_group_repository()
            await groups.lock(user_id=user_id)
            found = await groups.get_groups(asked, user_id=user_id)
            for artist_id in asked:
                if artist_id not in found:
                    raise NotFoundError(f"Artist {artist_id} not found")

            await groups.forget_answers(
                await _overruled(
                    uow, command, found[command.artist_id], found[command.other_id]
                ),
                user_id=user_id,
            )
            if command.same is not None:
                await groups.save_answer(
                    ArtistAnswer(pair_of(*asked), command.same, datetime.now(UTC)),
                    user_id=user_id,
                )
            await regroup(uow, user_id=user_id)
            now = await groups.get_groups([command.artist_id], user_id=user_id)
            await uow.commit()
        return AnswerSameArtistResult(now[command.artist_id].lead_id)


async def _overruled(
    uow: UnitOfWorkProtocol,
    command: AnswerSameArtistCommand,
    group: ArtistGroup,
    other: ArtistGroup,
) -> set[Pair]:
    """The pairs whose older answers go against this one."""
    pair = pair_of(command.artist_id, command.other_id)
    groups = uow.get_artist_group_repository()
    if group.lead_id != other.lead_id:
        if command.same is False:
            return set()
        across = {pair_of(a, b) for a in group.ids for b in other.ids}
        answers = await groups.get_answers(list(group.ids), user_id=command.user_id)
        return {pair} | {a.pair for a in answers if a.pair in across and not a.same}
    if command.same is not False:
        return {pair}
    artists = await groups.list_joinable(user_id=command.user_id)
    ids = [artist.id for artist in artists]
    stay = group_without(
        command.other_id,
        command.artist_id,
        artists,
        await groups.get_answers(ids, user_id=command.user_id),
        await groups.find_credited_together(ids, user_id=command.user_id),
    )
    return {pair_of(command.other_id, artist_id) for artist_id in stay}
