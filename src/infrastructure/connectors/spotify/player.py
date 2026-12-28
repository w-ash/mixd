"""Reads and steers the user's Spotify player."""

from collections.abc import Callable, Mapping
from http import HTTPStatus
import math
import time
from typing import Final

from attrs import define, field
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


@define(slots=True)
class PlayerPause:
    """How long no request to the player may go out, for any user.

    All users of this server share one quota, so one 429 speaks for them all.
    """

    _clock: Callable[[], float] = time.monotonic
    _until: float = field(default=0.0, init=False)

    def begin(self, seconds: float) -> None:
        """Hold requests back. A pause that lasts longer already stays."""
        self._until = max(self._until, self._clock() + seconds)

    def raise_if_on(self) -> None:
        """Raise ``RequestTurnedAwayError`` while the pause lasts."""
        left = self._until - self._clock()
        if left > 0:
            raise RequestTurnedAwayError(
                service_label("spotify"), retry_after_seconds=math.ceil(left)
            )


_pause = PlayerPause()


@define(slots=True)
class SpotifyPlayer:
    """The user's player at Spotify, as ``PlaybackController`` describes it."""

    _client: SpotifyAPIClient
    _shared_pause: PlayerPause = field(factory=lambda: _pause)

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
        self._shared_pause.raise_if_on()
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
                self._shared_pause.begin(seconds or _DEFAULT_PAUSE_SECONDS)
                logger.warning("Spotify takes no player requests", seconds=seconds)
                self._shared_pause.raise_if_on()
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
