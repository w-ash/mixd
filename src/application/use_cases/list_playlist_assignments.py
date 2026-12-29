"""List the user's playlist rules, with what they stand on."""

from collections.abc import Sequence

from attrs import define

from src.domain.entities.playlist_assignment import PlaylistRuleSummary
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class ListPlaylistAssignmentsCommand:
    user_id: str


@define(frozen=True, slots=True)
class ListPlaylistAssignmentsResult:
    assignments: Sequence[PlaylistRuleSummary]


@define(slots=True)
class ListPlaylistAssignmentsUseCase:
    """Reads the rules of every service, by service and playlist name."""

    async def execute(
        self, command: ListPlaylistAssignmentsCommand, uow: UnitOfWorkProtocol
    ) -> ListPlaylistAssignmentsResult:
        async with uow:
            repo = uow.get_playlist_assignment_repository()
            return ListPlaylistAssignmentsResult(
                await repo.list_summaries(user_id=command.user_id)
            )
