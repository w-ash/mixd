"""See and steer what the user's streaming service plays.

Whatever ends a read or a command is a state in the result. Neither use case reads
the database while this process holds the user's sign-in, because an open tab asks
every few seconds.
"""

from collections.abc import Mapping
from typing import Final

from attrs import define

from src.application.connector_protocols import PlaybackController
from src.application.use_cases._shared.connector_catalog import descriptors_with
from src.application.use_cases._shared.connector_resolver import resolve_capability
from src.domain.entities.connector import (
    Connection,
    ConnectionState,
    ConnectorDescriptor,
)
from src.domain.entities.playback import (
    Playback,
    PlaybackAction,
    PlaybackState,
    SteerOutcome,
)
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ConnectorAuthRequiredError,
    NoActiveDeviceError,
    PlaybackRefusedError,
    RequestTurnedAwayError,
    ServiceUnavailableError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

_BEST_FIRST: Final[Mapping[ConnectionState, int]] = {
    "usable": 0,
    "scope_missing": 1,
    "reconnect": 2,
    "not_connected": 3,
}


async def _playing_service(
    uow: UnitOfWorkProtocol, user_id: str
) -> tuple[ConnectorDescriptor, Connection]:
    """The first service with a player that the user is signed in to.

    Without a sign-in that works, the one that is nearest to it.
    """
    connections = uow.get_connection_provider()
    verdicts = [
        (
            service,
            await connections.recent_connection(service.name, user_id, "playback"),
        )
        for service in descriptors_with("playback")
    ]
    return min(verdicts, key=lambda verdict: _BEST_FIRST[verdict[1].state])


def _player(
    service: ConnectorDescriptor, connection: Connection, uow: UnitOfWorkProtocol
) -> PlaybackController:
    """The user's player.

    Raises:
        ConnectorAuthRequiredError: The user has to sign in first.
    """
    if connection.state != "usable":
        raise ConnectorAuthRequiredError(
            service.name, connection.state, label=service.display_name
        )
    return resolve_capability(service.name, uow, PlaybackController)


@define(frozen=True, slots=True)
class GetNowPlayingCommand:
    user_id: str


@define(frozen=True, slots=True)
class GetNowPlayingResult:
    """``playback`` is set for ``playing`` and ``paused`` only."""

    service: ConnectorDescriptor
    state: PlaybackState
    playback: Playback | None = None
    message: str | None = None
    retry_after_seconds: int | None = None


@define(slots=True)
class GetNowPlayingUseCase:
    async def execute(
        self, command: GetNowPlayingCommand, uow: UnitOfWorkProtocol
    ) -> GetNowPlayingResult:
        async with uow:
            service, connection = await _playing_service(uow, command.user_id)
            label = service.display_name
            try:
                playback = await _player(service, connection, uow).read_playback()
            except ConnectorAuthRequiredError as error:
                return GetNowPlayingResult(service, error.reason, message=str(error))
            except ConnectorActionRequiredError as error:
                return GetNowPlayingResult(service, "refused", message=str(error))
            except PlaybackRefusedError:
                return GetNowPlayingResult(
                    service,
                    "refused",
                    message=f"{label} doesn't show mixd what plays on this account.",
                )
            except RequestTurnedAwayError as error:
                return GetNowPlayingResult(
                    service,
                    "unavailable",
                    message=str(error),
                    retry_after_seconds=error.retry_after_seconds,
                )
            except ServiceUnavailableError:
                return GetNowPlayingResult(
                    service, "unavailable", message=f"{label} gave no answer."
                )
        if playback is None:
            return GetNowPlayingResult(service, "nothing")
        return GetNowPlayingResult(
            service, "playing" if playback.is_playing else "paused", playback
        )


@define(frozen=True, slots=True)
class SteerPlaybackCommand:
    """``position_ms`` is for a seek, which needs it."""

    user_id: str
    action: PlaybackAction
    position_ms: int | None = None

    def __attrs_post_init__(self) -> None:
        if self.action == "seek" and self.position_ms is None:
            raise ValueError("A seek needs a position")


@define(frozen=True, slots=True)
class SteerPlaybackResult:
    outcome: SteerOutcome
    message: str | None = None
    retry_after_seconds: int | None = None


@define(slots=True)
class SteerPlaybackUseCase:
    async def execute(
        self, command: SteerPlaybackCommand, uow: UnitOfWorkProtocol
    ) -> SteerPlaybackResult:
        async with uow:
            service, connection = await _playing_service(uow, command.user_id)
            label = service.display_name
            try:
                await _player(service, connection, uow).steer_playback(
                    command.action, command.position_ms
                )
            except ConnectorAuthRequiredError as error:
                return SteerPlaybackResult(error.reason, str(error))
            except ConnectorActionRequiredError as error:
                return SteerPlaybackResult("unavailable", str(error))
            except NoActiveDeviceError:
                return SteerPlaybackResult(
                    "no_device",
                    f"{label} isn't active on any of your devices. Start a song there first.",
                )
            except PlaybackRefusedError:
                return SteerPlaybackResult(
                    "cannot_control", f"{label} can't control this device."
                )
            except RequestTurnedAwayError as error:
                return SteerPlaybackResult(
                    "unavailable", str(error), error.retry_after_seconds
                )
            except ServiceUnavailableError:
                return SteerPlaybackResult(
                    "no_answer", f"{label} gave no answer. It may have worked."
                )
        return SteerPlaybackResult("done")


async def run_get_now_playing(user_id: str) -> GetNowPlayingResult:
    """Read what plays via execute_use_case."""
    from src.application.runner import execute_use_case

    command = GetNowPlayingCommand(user_id)
    return await execute_use_case(
        lambda uow: GetNowPlayingUseCase().execute(command, uow), user_id=user_id
    )


async def run_steer_playback(
    user_id: str, action: PlaybackAction, position_ms: int | None = None
) -> SteerPlaybackResult:
    """Send one command via execute_use_case."""
    from src.application.runner import execute_use_case

    command = SteerPlaybackCommand(user_id, action, position_ms)
    return await execute_use_case(
        lambda uow: SteerPlaybackUseCase().execute(command, uow), user_id=user_id
    )
