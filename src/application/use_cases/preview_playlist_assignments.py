"""Tell which rating rules a new one would replace. Changes nothing."""

from collections.abc import Sequence
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.replaced_rules import (
    find_replaced_rules,
    require_seen_playlists,
)
from src.domain.entities.playlist_assignment import (
    PlaylistRuleSummary,
    as_rating,
)
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class PreviewPlaylistAssignmentsCommand:
    user_id: str
    connector_playlist_ids: Sequence[UUID]
    raw_action_value: str


@define(frozen=True, slots=True)
class PreviewPlaylistAssignmentsResult:
    """Empty: there is nothing to ask the user."""

    replaces: Sequence[PlaylistRuleSummary]
    # Different songs that still have a rating from one of these rules.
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
            _ = await require_seen_playlists(playlist_ids, uow, user_id=user_id)
            replaced = await find_replaced_rules(
                playlist_ids, rating, uow, user_id=user_id
            )
            summaries = (
                await uow.get_playlist_assignment_repository().list_summaries(
                    user_id=user_id
                )
                if replaced.rules
                else []
            )
        ids = set(replaced.ids)
        return PreviewPlaylistAssignmentsResult(
            [rule for rule in summaries if rule.id in ids], len(replaced.songs)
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
