"""Remove a playlist rule. The ratings and tags that it gave stay.

The songs that it had handled go with it (a cascade), so no later run takes back what
it gave.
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
            deleted = await repo.delete_assignment(
                command.assignment_id, user_id=command.user_id
            )
            if deleted:
                await uow.commit()
            return DeletePlaylistAssignmentResult(deleted=deleted)
