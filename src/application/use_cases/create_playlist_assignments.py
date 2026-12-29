"""Give several playlists of one service the same rule.

The sync of the service's playlist rules applies it. Refuses a playlist that the
user's own account has not shown them: a rule would reveal which of their tracks it
holds.
"""

from collections.abc import Sequence
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.domain.entities.playlist_assignment import (
    AssignmentActionType,
    PlaylistAssignment,
    PlaylistRuleSummary,
)
from src.domain.exceptions import ConnectorAuthRequiredError, NotFoundError
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class CreatePlaylistAssignmentsCommand:
    user_id: str
    connector_playlist_ids: Sequence[UUID]
    action_type: AssignmentActionType
    raw_action_value: str
    # Leave the songs that are in the playlists already as they are.
    only_songs_added_later: bool = False


@define(frozen=True, slots=True)
class CreatePlaylistAssignmentsResult:
    """The rule of each playlist, and the service that they are on."""

    service: str
    assignments: Sequence[PlaylistRuleSummary]
    # How many of them were not there before.
    created: int


@define(slots=True)
class CreatePlaylistAssignmentsUseCase:
    async def execute(
        self, command: CreatePlaylistAssignmentsCommand, uow: UnitOfWorkProtocol
    ) -> CreatePlaylistAssignmentsResult:
        """Store the rule for all of the playlists, or for none.

        Raises:
            NotFoundError: If the user's account has not shown one of the playlists.
            ValueError: If they are on several services, or the value is no rating
                and no tag.
            ConnectorAuthRequiredError: If the user has to sign in to the service.
        """
        user_id = command.user_id
        playlist_ids = list(dict.fromkeys(command.connector_playlist_ids))
        rules = [
            PlaylistAssignment.create(
                user_id=user_id,
                connector_playlist_id=playlist_id,
                action_type=command.action_type,
                raw_action_value=command.raw_action_value,
                only_songs_added_later=command.only_songs_added_later,
            )
            for playlist_id in playlist_ids
        ]
        async with uow:
            labels = await uow.get_connector_playlist_repository().get_labels(
                playlist_ids, user_id=user_id
            )
            for playlist_id in playlist_ids:
                label = labels.get(playlist_id)
                if label is None or label.name is None:
                    raise NotFoundError(f"Connector playlist {playlist_id} not found")
            services = sorted({label.connector_name for label in labels.values()})
            if len(services) != 1:
                raise ValueError("The playlists of one rule must be on one service")
            [service] = services
            connection = await uow.get_connection_provider().connection(
                service, user_id, "playlist_import"
            )
            if connection.state != "usable":
                raise ConnectorAuthRequiredError(
                    service,
                    connection.state,
                    label=default_connector_catalog().describe(service).display_name,
                )

            repo = uow.get_playlist_assignment_repository()
            created = await repo.create_assignments(rules, user_id=user_id)
            stored = [
                rule
                for rule in await repo.list_summaries(user_id=user_id)
                if rule.connector_playlist_id in labels
                and rule.action_type == command.action_type
                and rule.action_value == rules[0].action_value
            ]
            await uow.commit()
        return CreatePlaylistAssignmentsResult(service, stored, len(created))


async def run_create_playlist_assignments(
    user_id: str,
    connector_playlist_ids: Sequence[UUID],
    action_type: AssignmentActionType,
    raw_action_value: str,
    *,
    only_songs_added_later: bool = False,
) -> CreatePlaylistAssignmentsResult:
    """Convenience wrapper for CLI / API handlers."""
    from src.application.runner import execute_use_case

    command = CreatePlaylistAssignmentsCommand(
        user_id=user_id,
        connector_playlist_ids=connector_playlist_ids,
        action_type=action_type,
        raw_action_value=raw_action_value,
        only_songs_added_later=only_songs_added_later,
    )
    return await execute_use_case(
        lambda uow: CreatePlaylistAssignmentsUseCase().execute(command, uow),
        user_id=user_id,
    )
