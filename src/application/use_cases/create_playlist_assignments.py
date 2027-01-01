"""Give several playlists of one service the same rule.

The sync of the service's playlist rules applies it. Refuses a playlist that the
user's own account has not shown them: a rule would reveal which of their tracks it
holds.
"""

from collections.abc import Mapping, Sequence
from uuid import UUID, uuid7

from attrs import define, evolve

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases._shared.replaced_rules import (
    find_replaced_rules,
    require_seen_playlists,
)
from src.application.use_cases._shared.sign_in import sign_in_error
from src.domain.entities.playlist import ConnectorPlaylistLabel
from src.domain.entities.playlist_assignment import (
    AssignmentActionType,
    PlaylistAssignment,
    PlaylistRuleSummary,
    ReplacedRatings,
)
from src.domain.entities.preference import PreferenceEvent, PreferenceState
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class CreatePlaylistAssignmentsCommand:
    user_id: str
    connector_playlist_ids: Sequence[UUID]
    action_type: AssignmentActionType
    raw_action_value: str
    # Needed if songs still have the rating of a rule that this one replaces.
    replaced_ratings: ReplacedRatings | None = None


@define(frozen=True, slots=True)
class CreatePlaylistAssignmentsResult:
    """The rule of each playlist, and the service that they are on."""

    service: str
    assignments: Sequence[PlaylistRuleSummary]
    # How many of them were not there before, or gave another rating.
    created: int
    # How many songs of the replaced rules have the new rating now.
    changed_count: int = 0


@define(slots=True)
class CreatePlaylistAssignmentsUseCase:
    async def execute(
        self, command: CreatePlaylistAssignmentsCommand, uow: UnitOfWorkProtocol
    ) -> CreatePlaylistAssignmentsResult:
        """Store the rule for all of the playlists, or for none.

        A playlist's old rating rule becomes the new one, so it has handled the same
        songs, and none of them counts as new.

        Raises:
            NotFoundError: If the user's account has not shown one of the playlists.
            ValueError: If they are on several services, or the value is no rating
                and no tag, or the rule replaces another one and the command doesn't
                say what happens to the songs that still have its rating.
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
            )
            for playlist_id in playlist_ids
        ]
        async with uow:
            labels = await require_seen_playlists(playlist_ids, uow, user_id=user_id)
            services = sorted({label.connector_name for label in labels.values()})
            if len(services) != 1:
                raise ValueError("The playlists of one rule must be on one service")
            [service] = services
            connection = await uow.get_connection_provider().connection(
                service, user_id, "playlist_import"
            )
            if connection.state != "usable":
                raise sign_in_error(
                    default_connector_catalog().describe(service), connection
                )

            repo = uow.get_playlist_assignment_repository()
            replaced = changed = 0
            if command.action_type == "set_preference":
                replaced, changed = await _replace(
                    command, rules[0].as_preference_state(), labels, uow
                )
            created = await repo.create_assignments(
                [
                    evolve(rule, playlist_name=labels[rule.connector_playlist_id].name)
                    for rule in rules
                ],
                user_id=user_id,
            )
            stored = [
                rule
                for rule in await repo.list_summaries(
                    user_id=user_id, connector_playlist_ids=playlist_ids
                )
                if rule.action_type == command.action_type
                and rule.action_value == rules[0].action_value
            ]
            await uow.commit()
        return CreatePlaylistAssignmentsResult(
            service, stored, replaced + len(created), changed
        )


async def _replace(
    command: CreatePlaylistAssignmentsCommand,
    rating: PreferenceState,
    labels: Mapping[UUID, ConnectorPlaylistLabel],
    uow: UnitOfWorkProtocol,
) -> tuple[int, int]:
    """Give the playlists' other rating rules this rating, and their songs if asked.

    The ratings that change are no ratings by hand, so they take no like back at a
    service. Gives how many rules and how many songs changed.

    Raises:
        ValueError: If songs still have the rating of such a rule, and no choice.
    """
    user_id = command.user_id
    old = await find_replaced_rules(
        labels.keys(), rating, uow, user_id=user_id, for_update=True
    )
    if not old.rules:
        return 0, 0
    if old.songs and command.replaced_ratings is None:
        names = ", ".join(
            f"'{labels[rule.connector_playlist_id].name}' ({rule.action_value})"
            for rule in old.rules
        )
        raise ValueError(
            f"This replaces the rating rule of {names}. Say with replaced_ratings what "
            f"happens to the {len(old.songs)} songs that still have the old rating: "
            "'change' or 'keep'."
        )
    await uow.get_playlist_assignment_repository().change_rating(
        old.ids, rating, user_id=user_id
    )
    if command.replaced_ratings != "change":
        return len(old.rules), 0

    ratings = uow.get_preference_repository()
    # The user can have rated one of them by hand since the lookup.
    rated = [
        r
        for r in (
            await ratings.get_preferences(old.songs, user_id=user_id, for_update=True)
        ).values()
        if r.source == "playlist_assignment"
    ]
    # They keep the date, which says when the song was added to the playlist.
    await ratings.set_preferences(
        [evolve(r, id=uuid7(), state=rating) for r in rated], user_id=user_id
    )
    _ = await ratings.add_events(
        [
            PreferenceEvent(
                user_id=user_id,
                track_id=r.track_id,
                old_state=r.state,
                new_state=rating,
                source=r.source,
                preferred_at=r.preferred_at,
            )
            for r in rated
        ],
        user_id=user_id,
    )
    return len(old.rules), len(rated)


async def run_create_playlist_assignments(
    user_id: str,
    connector_playlist_ids: Sequence[UUID],
    action_type: AssignmentActionType,
    raw_action_value: str,
    *,
    replaced_ratings: ReplacedRatings | None = None,
) -> CreatePlaylistAssignmentsResult:
    """Convenience wrapper for CLI / API handlers."""
    from src.application.runner import execute_use_case

    command = CreatePlaylistAssignmentsCommand(
        user_id=user_id,
        connector_playlist_ids=connector_playlist_ids,
        action_type=action_type,
        raw_action_value=raw_action_value,
        replaced_ratings=replaced_ratings,
    )
    return await execute_use_case(
        lambda uow: CreatePlaylistAssignmentsUseCase().execute(command, uow),
        user_id=user_id,
    )
