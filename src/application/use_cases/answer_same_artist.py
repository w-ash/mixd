"""Use cases for the user's answer about two artists: the same act, or two acts.

The answers are stored, and what is shown as one follows from them. Each artist
stands for the group that it is shown in, and ``other_id`` is the one that joins or
leaves. :func:`~src.domain.matching.artist_groups.answer_changes` says what an answer
changes in the older ones.

An answer can replace several older ones. So it gives back what it replaced, and
the undo writes that: the groups are then what they were.
"""

from collections.abc import Collection
from datetime import UTC, datetime
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.artist_groups import regroup
from src.domain.exceptions import NotFoundError
from src.domain.matching.artist_groups import AnswerChanges, answer_changes
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class AnswerSameArtistCommand:
    """What the user says about two artists."""

    user_id: str
    artist_id: UUID
    other_id: UUID
    same: bool


@define(frozen=True, slots=True)
class AnswerSameArtistResult:
    """``replaced`` is what each pair had before that the answer changed."""

    replaced: AnswerChanges


@define(slots=True)
class AnswerSameArtistUseCase:
    """Store one answer, and group the artists again."""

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
            artists = await groups.list_joinable(user_id=user_id, also=asked)
            ids = {artist.id for artist in artists}
            _require_all(asked, ids)
            answers = await groups.get_answers(ids, user_id=user_id)
            changes = answer_changes(
                *asked,
                command.same,
                at=datetime.now(UTC),
                artists=artists,
                answers=answers,
                credited_together=await groups.find_credited_together(
                    ids, user_id=user_id
                ),
            )
            await _write(uow, changes, user_id=user_id)
        before = {answer.pair: answer for answer in answers}
        return AnswerSameArtistResult({pair: before.get(pair) for pair in changes})


@define(frozen=True, slots=True)
class UndoSameArtistAnswerCommand:
    """``replaced`` is what the answer to undo gave back."""

    user_id: str
    replaced: AnswerChanges


@define(frozen=True, slots=True)
class UndoSameArtistAnswerResult:
    """Nothing: the artists are shown as before the answer."""


@define(slots=True)
class UndoSameArtistAnswerUseCase:
    """Put back what an answer replaced, and group the artists again."""

    async def execute(
        self, command: UndoSameArtistAnswerCommand, uow: UnitOfWorkProtocol
    ) -> UndoSameArtistAnswerResult:
        """Write the older answers.

        Raises:
            NotFoundError: An artist does not exist, or belongs to another user.
        """
        user_id = command.user_id
        named = {artist_id for pair in command.replaced for artist_id in pair}
        async with uow:
            groups = uow.get_artist_group_repository()
            await groups.lock(user_id=user_id)
            _require_all(named, await groups.get_groups(named, user_id=user_id))
            await _write(uow, command.replaced, user_id=user_id)
        return UndoSameArtistAnswerResult()


def _require_all(asked: Collection[UUID], found: Collection[UUID]) -> None:
    """Raise NotFoundError for an artist that the user does not have."""
    for artist_id in asked:
        if artist_id not in found:
            raise NotFoundError(f"Artist {artist_id} not found")


async def _write(
    uow: UnitOfWorkProtocol, changes: AnswerChanges, *, user_id: str
) -> None:
    """Change the user's answers, group the artists again, and commit."""
    groups = uow.get_artist_group_repository()
    await groups.forget_answers(
        [pair for pair, answer in changes.items() if answer is None], user_id=user_id
    )
    await groups.save_answers(
        [answer for answer in changes.values() if answer is not None], user_id=user_id
    )
    await regroup(uow, user_id=user_id)
    await uow.commit()
