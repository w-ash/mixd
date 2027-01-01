"""Tell which rating rules a new one would replace. Changes nothing."""

from collections.abc import Sequence
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.replaced_rules import (
    find_replaced_rules,
    require_seen_playlists,
)
from src.domain.entities.playlist_assignment import as_rating
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class PreviewPlaylistAssignmentsCommand:
    user_id: str
    connector_playlist_ids: Sequence[UUID]
    raw_action_value: str


@define(frozen=True, slots=True)
class ReplacedRule:
    """A playlist's rating rule that the new one would replace."""

    connector_playlist_id: UUID
    playlist_name: str
    action_value: str


@define(frozen=True, slots=True)
class PreviewPlaylistAssignmentsResult:
    """Empty: the new rule replaces none."""

    # By service and playlist name.
    replaces: Sequence[ReplacedRule]
    # Different songs that still have a rating from one of these rules. Without one
    # there is nothing to ask the user.
    song_count: int


@define(slots=True)
class PreviewPlaylistAssignmentsUseCase:
    async def execute(
        self, command: PreviewPlaylistAssignmentsCommand, uow: UnitOfWorkProtocol
    ) -> PreviewPlaylistAssignmentsResult:
        """Look up the rules and count their songs.

        Raises:
            NotFoundError: If the user's account has not shown one of the playlists.
            ValueError: If the value is no rating.
        """
        user_id, playlist_ids = command.user_id, command.connector_playlist_ids
        rating = as_rating(command.raw_action_value)
        async with uow:
            labels = await require_seen_playlists(playlist_ids, uow, user_id=user_id)
            replaced = await find_replaced_rules(
                playlist_ids, rating, uow, user_id=user_id
            )
        rules = sorted(
            replaced.rules,
            key=lambda rule: (
                labels[rule.connector_playlist_id].connector_name,
                labels[rule.connector_playlist_id].display_name.casefold(),
            ),
        )
        return PreviewPlaylistAssignmentsResult(
            [
                ReplacedRule(
                    rule.connector_playlist_id,
                    labels[rule.connector_playlist_id].display_name,
                    rule.action_value,
                )
                for rule in rules
            ],
            len(replaced.songs),
        )


async def run_preview_playlist_assignments(
    user_id: str, connector_playlist_ids: Sequence[UUID], raw_action_value: str
) -> PreviewPlaylistAssignmentsResult:
    """Look up what a new rating rule replaces, for the interfaces."""
    from src.application.runner import execute_use_case

    command = PreviewPlaylistAssignmentsCommand(
        user_id, connector_playlist_ids, raw_action_value
    )
    return await execute_use_case(
        lambda uow: PreviewPlaylistAssignmentsUseCase().execute(command, uow),
        user_id=user_id,
    )
