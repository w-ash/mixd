"""Reads and steers the user's Spotify player."""

from collections.abc import Mapping
from http import HTTPStatus
import math
from typing import Final

from attrs import define
import httpx2
from pydantic import ValidationError

from src.config import get_logger
from src.domain.entities.playback import Playback, PlaybackAction
from src.domain.exceptions import (
    NoActiveDeviceError,
    PlaybackRefusedError,
    RequestTurnedAwayError,
    ServiceUnavailableError,
)
from src.infrastructure.connectors._shared.connections import service_label
from src.infrastructure.connectors._shared.http_client import parse_json_body
from src.infrastructure.connectors._shared.rate_limiting import ConnectorRateLimiter
from src.infrastructure.connectors._shared.retry_policies import retry_after_seconds
from src.infrastructure.connectors.spotify.client import SpotifyAPIClient
from src.infrastructure.connectors.spotify.conversions import convert_spotify_playing
from src.infrastructure.connectors.spotify.models import SpotifyCurrentlyPlaying

logger = get_logger(__name__).bind(service="spotify_player")

# Spotify counts requests over 30 seconds. For a 429 that names no time.
_DEFAULT_PAUSE_SECONDS: Final = 30.0

_COMMANDS: Final[Mapping[PlaybackAction, tuple[str, str]]] = {
    "pause": ("PUT", "/me/player/pause"),
    "resume": ("PUT", "/me/player/play"),
    "next": ("POST", "/me/player/next"),
    "previous": ("POST", "/me/player/previous"),
    "seek": ("PUT", "/me/player/seek"),
}


# All users of this server share one quota, so one 429 stops the requests of them
# all. Imports have a limiter of their own, and neither holds the other back.
_limiter = ConnectorRateLimiter(rate_per_second=None)


def _raise_if_paused() -> None:
    """Raise ``RequestTurnedAwayError`` while no request to the player may go out."""
    if left := _limiter.pause_left:
        raise RequestTurnedAwayError(
            service_label("spotify"), retry_after_seconds=math.ceil(left)
        )


@define(slots=True)
class SpotifyPlayer:
    """The user's player at Spotify, as ``PlaybackController`` describes it."""

    _client: SpotifyAPIClient

    async def read(self) -> Playback | None:
        """What plays or is paused. None: nothing, or no device is active."""
        response = await self._send(
            "read_player",
            "GET",
            "/me/player/currently-playing",
            {"additional_types": "track,episode"},
        )
        if response.status_code in {HTTPStatus.NO_CONTENT, HTTPStatus.NOT_FOUND}:
            return None
        try:
            playing = SpotifyCurrentlyPlaying.model_validate(parse_json_body(response))
        except ValidationError as error:
            logger.exception("Spotify's answer about what plays can't be read")
            raise ServiceUnavailableError(
                "Spotify's answer about what plays can't be read."
            ) from error
        return convert_spotify_playing(playing)

    async def steer(self, action: PlaybackAction, position_ms: int | None) -> None:
        """Send one command to the active device."""
        method, path = _COMMANDS[action]
        params: dict[str, str | int] = {}
        if action == "seek":
            if position_ms is None:
                raise ValueError("A seek needs a position")
            params["position_ms"] = position_ms
        response = await self._send(f"player_{action}", method, path, params)
        if response.status_code == HTTPStatus.NOT_FOUND:
            raise NoActiveDeviceError("Spotify has no active device.")

    async def _send(
        self, operation: str, method: str, path: str, params: Mapping[str, str | int]
    ) -> httpx2.Response:
        """Send one request, once. Gives a success or a 404, and raises otherwise."""
        _raise_if_paused()
        try:
            response = await self._client.ask_player(operation, method, path, params)
        except httpx2.RequestError as error:
            raise ServiceUnavailableError("Spotify gave no answer.") from error
        except httpx2.HTTPStatusError as error:
            # The token endpoint's: the player did not get the request, or gave a 401.
            raise RequestTurnedAwayError(service_label("spotify")) from error
        match response.status_code:
            case HTTPStatus.TOO_MANY_REQUESTS:
                seconds = retry_after_seconds(response)
                _limiter.pause_for(seconds or _DEFAULT_PAUSE_SECONDS)
                logger.warning("Spotify takes no player requests", seconds=seconds)
                _raise_if_paused()
            case HTTPStatus.UNAUTHORIZED:
                logger.warning("Spotify refused the token that it has just renewed")
                raise RequestTurnedAwayError(service_label("spotify"))
            case HTTPStatus.FORBIDDEN:
                raise PlaybackRefusedError("Spotify refused a player request.")
            case HTTPStatus.NOT_FOUND:
                return response
            case _ if not response.is_success:
                raise ServiceUnavailableError(
                    f"Spotify answered {response.status_code} for the player."
                )
            case _:
                pass
        return response
