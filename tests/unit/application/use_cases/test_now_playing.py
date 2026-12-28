"""Which service's player the user sees, and what mixd's own faults look like there."""

from unittest.mock import AsyncMock, MagicMock

from attrs import evolve
import pytest

from src.application.use_cases import now_playing
from src.application.use_cases.now_playing import (
    GetNowPlayingCommand,
    GetNowPlayingUseCase,
    SteerPlaybackCommand,
    SteerPlaybackUseCase,
)
from src.domain.entities.connector import Connection, ConnectionState
from src.domain.exceptions import ConnectorAuthRequiredError, ConnectorInstanceError
from src.infrastructure.connectors.discovery import describe_connector
from tests.fixtures import make_mock_uow


class _Player:
    """A player whose every call ends in ``error``, or in nothing that plays."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def read_playback(self) -> None:
        if self.error:
            raise self.error

    async def steer_playback(self, action: str, position_ms: int | None = None) -> None:
        if self.error:
            raise self.error


def _uow(player: _Player, **states: ConnectionState):
    """A user with these sign-ins, by service."""
    uow = make_mock_uow()
    spotify = describe_connector("spotify")
    connections = AsyncMock()
    connections.recent_connection.side_effect = lambda service, *_: Connection(
        state=states[service]
    )
    uow.get_connection_provider = MagicMock(return_value=connections)
    provider = MagicMock()
    provider.describe.side_effect = lambda name: evolve(spotify, name=name)
    provider.get_connector.return_value = player
    uow.get_service_connector_provider = MagicMock(return_value=provider)
    return uow


@pytest.fixture(autouse=True)
def two_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """Today only Spotify has a player; the rule is for the second one."""
    spotify = describe_connector("spotify")
    services = [evolve(spotify, name=name) for name in ("first", "second")]
    monkeypatch.setattr(now_playing, "descriptors_with", lambda _: services)


@pytest.mark.parametrize(
    ("first", "second", "seen", "state"),
    [
        ("usable", "usable", "first", "nothing"),
        ("not_connected", "usable", "second", "nothing"),
        ("reconnect", "usable", "second", "nothing"),
        ("not_connected", "scope_missing", "second", "scope_missing"),
        ("not_connected", "not_connected", "first", "not_connected"),
    ],
)
async def test_the_service_that_works_is_the_one_that_is_shown(
    first: ConnectionState, second: ConnectionState, seen: str, state: str
):
    uow = _uow(_Player(), first=first, second=second)

    result = await GetNowPlayingUseCase().execute(GetNowPlayingCommand("u1"), uow)

    assert (result.service.name, result.state) == (seen, state)


@pytest.mark.parametrize(
    ("error", "state", "outcome"),
    [
        (ConnectorAuthRequiredError("first"), "reconnect", "reconnect"),
        (ConnectorInstanceError("first"), "refused", "unavailable"),
    ],
    ids=["the sign-in died just now", "the server's own credentials"],
)
async def test_a_fault_that_somebody_has_to_mend_is_told_as_a_state(
    error: Exception, state: str, outcome: str
):
    uow = _uow(_Player(error), first="usable", second="not_connected")

    read = await GetNowPlayingUseCase().execute(GetNowPlayingCommand("u1"), uow)
    steer = await SteerPlaybackUseCase().execute(
        SteerPlaybackCommand("u1", "next"), uow
    )

    assert (read.state, read.message) == (state, str(error))
    assert (steer.outcome, steer.message) == (outcome, str(error))
