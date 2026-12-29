"""Read and update the acting user's settings.

The user wants their preferences, such as the theme and from which rating mixd likes a
song on each service, to follow them across devices.
"""

from attrs import define, field

from src.application.use_cases._shared.likes_from import (
    LIKES_FROM,
    check_services,
    likes_from_of,
    with_likes_from,
)
from src.domain.entities.preference import states_from
from src.domain.entities.shared import JsonDict, empty_json_map
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class GetUserSettingsCommand:
    """Whose settings to read."""

    user_id: str


@define(frozen=True, slots=True)
class PatchUserSettingsCommand:
    """A partial update — only the keys the user changed."""

    user_id: str
    updates: JsonDict = field(factory=empty_json_map)


@define(frozen=True, slots=True)
class UserSettingsResult:
    """The user's full settings after the operation."""

    settings: JsonDict = field(factory=empty_json_map)


@define(slots=True)
class GetUserSettingsUseCase:
    """Read the acting user's settings, with defaults filled in."""

    async def execute(
        self, command: GetUserSettingsCommand, uow: UnitOfWorkProtocol
    ) -> UserSettingsResult:
        settings = await uow.get_user_settings_repository().load(command.user_id)
        return UserSettingsResult(settings=with_likes_from(settings))


@define(slots=True)
class PatchUserSettingsUseCase:
    """Merge a partial update into the acting user's settings.

    A new setting for likes takes none back. A song that counts as liked under it has
    its earlier request to take the like back cleared, so that a later setting doesn't
    bring the request to life again.
    """

    async def execute(
        self, command: PatchUserSettingsCommand, uow: UnitOfWorkProtocol
    ) -> UserSettingsResult:
        """Apply the update.

        Raises:
            ValueError: If it names a service that mixd sends no likes to.
        """
        changed = command.updates.get(LIKES_FROM)
        services = list(changed) if isinstance(changed, dict) else []
        check_services(services)
        async with uow:
            merged = await uow.get_user_settings_repository().patch(
                command.updates, command.user_id
            )
            levels = likes_from_of(merged)
            for service in services:
                await uow.get_like_repository().cancel_removals_of_rated(
                    service, states_from(levels[service]), user_id=command.user_id
                )
            await uow.commit()
        return UserSettingsResult(settings=with_likes_from(merged))
