"""Remove a playlist rule. The ratings and tags that it gave stay.

The rule can come back as it was: see ``RestorePlaylistAssignmentUseCase``.
"""

from uuid import UUID

from attrs import define

from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class DeletePlaylistAssignmentCommand:
    user_id: str
    assignment_id: UUID


@define(frozen=True, slots=True)
class DeletePlaylistAssignmentResult:
    deleted: bool


@define(slots=True)
class DeletePlaylistAssignmentUseCase:
    async def execute(
        self,
        command: DeletePlaylistAssignmentCommand,
        uow: UnitOfWorkProtocol,
    ) -> DeletePlaylistAssignmentResult:
        async with uow:
            repo = uow.get_playlist_assignment_repository()
            deleted = await repo.remove_assignment(
                command.assignment_id, user_id=command.user_id
            )
            if deleted:
                await uow.commit()
            return DeletePlaylistAssignmentResult(deleted=deleted)
