"""Bring a removed playlist rule back, with the songs that it handled.

It works for every removed rule, also where the account no longer shows the playlist.
"""

from uuid import UUID

from attrs import define

from src.domain.entities.playlist_assignment import PlaylistRuleSummary
from src.domain.exceptions import NotFoundError, PlaylistHasRatingRuleError
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class RestorePlaylistAssignmentCommand:
    user_id: str
    assignment_id: UUID


@define(frozen=True, slots=True)
class RestorePlaylistAssignmentResult:
    assignment: PlaylistRuleSummary


@define(slots=True)
class RestorePlaylistAssignmentUseCase:
    async def execute(
        self, command: RestorePlaylistAssignmentCommand, uow: UnitOfWorkProtocol
    ) -> RestorePlaylistAssignmentResult:
        """Restore the rule. One that is there already stays as it is.

        If the user has made the same rule again since, that one stays, and the result
        names it.

        Raises:
            NotFoundError: If the user never had this rule.
            PlaylistHasRatingRuleError: If the playlist has another rating since.
        """
        user_id, rule_id = command.user_id, command.assignment_id
        async with uow:
            repo = uow.get_playlist_assignment_repository()
            restored = await repo.restore_assignment(rule_id, user_id=user_id)
            if restored is None:
                raise NotFoundError(f"Playlist rule {rule_id} not found")
            [summary] = [
                rule
                for rule in await repo.list_summaries(
                    user_id=user_id,
                    connector_playlist_ids=[restored.standing.connector_playlist_id],
                )
                if rule.id == restored.standing.id
            ]
            if restored.standing.action_value != restored.asked.action_value:
                raise PlaylistHasRatingRuleError(
                    summary.playlist_name, summary.action_value
                )
            await uow.commit()
        return RestorePlaylistAssignmentResult(summary)
