"""What the user sees of a fault that somebody has to mend."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.application.use_cases.now_playing import (
    GetNowPlayingCommand,
    GetNowPlayingUseCase,
    SteerPlaybackCommand,
    SteerPlaybackUseCase,
)
from src.domain.entities.connector import Connection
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


def _uow(player: _Player):
    """A user whose sign-in worked a moment ago."""
    uow = make_mock_uow()
    connections = AsyncMock()
    connections.recent_connection.return_value = Connection(state="usable")
    uow.get_connection_provider = MagicMock(return_value=connections)
    provider = MagicMock()
    provider.describe.side_effect = describe_connector
    provider.get_connector.return_value = player
    uow.get_service_connector_provider = MagicMock(return_value=provider)
    return uow


@pytest.mark.parametrize(
    ("error", "state", "outcome"),
    [
        (ConnectorAuthRequiredError("spotify"), "reconnect", "reconnect"),
        (ConnectorInstanceError("spotify"), "refused", "unavailable"),
    ],
    ids=["the sign-in died just now", "the server's own credentials"],
)
async def test_a_fault_that_somebody_has_to_mend_is_told_as_a_state(
    error: Exception, state: str, outcome: str
):
    uow = _uow(_Player(error))

    read = await GetNowPlayingUseCase().execute(GetNowPlayingCommand("u1"), uow)
    steer = await SteerPlaybackUseCase().execute(
        SteerPlaybackCommand("u1", "next"), uow
    )

    assert (read.state, read.message) == (state, str(error))
    assert (steer.outcome, steer.message) == (outcome, str(error))
