"""Likes on Spotify: a liked song is one that is saved in the user's library.

One request takes 40 songs, and Spotify refuses all of them for one that it doesn't
know. A refused request changed nothing, so its songs go out again in two halves, until
the song that is refused stands alone.
"""

from collections.abc import Mapping, Sequence
from http import HTTPStatus
from itertools import batched
from typing import Final, Literal
from uuid import UUID

from attrs import define, evolve
import httpx2

from src.config import get_logger
from src.config.constants import SpotifyConstants
from src.domain.entities import Track
from src.domain.entities.likes import LikeResult, LikeToRemove
from src.infrastructure.connectors._shared.http_client import got_no_answer
from src.infrastructure.connectors.spotify.client import SpotifyAPIClient
from src.infrastructure.connectors.spotify.conversions import track_uri

logger = get_logger(__name__).bind(service="spotify_library")

# Spotify says that a song of the request is wrong, not that it can't answer now.
_WRONG_SONG: Final = frozenset({HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND})

# So many wrong songs, and no right one, can't be chance: Spotify refuses the request.
_TOO_MANY_WRONG: Final = 10


@define(frozen=True, slots=True)
class _Failure:
    """Why one song was not changed."""

    error: str
    # The request may have worked.
    in_doubt: bool = False
    shares_request: bool = False
    # Spotify refuses the song itself, so it can't work the next time either.
    for_good: bool = False

    def as_result(self) -> LikeResult:
        if self.for_good:
            return LikeResult("unsendable")
        return LikeResult(
            "failed",
            self.error,
            shares_request=self.shares_request,
            may_be_there=self.in_doubt,
        )


async def save_songs(
    client: SpotifyAPIClient, songs: Sequence[Track]
) -> list[LikeResult]:
    """Save each song, with one result for each, in the order given.

    A song that is saved already is left alone and keeps its date. If Spotify doesn't
    say whether it is, the song has failed.

    Raises:
        ConnectorActionRequiredError: If the user or the server's owner has to act.
    """
    uris = _uris(songs)
    saved = await client.check_library_contains(list(dict.fromkeys(uris.values())))
    failures = await _change(
        client, "PUT", [uri for uri, is_saved in saved.items() if not is_saved]
    )

    def _result(song: Track) -> LikeResult:
        uri = uris.get(song.id)
        if uri is None:
            return LikeResult("unsendable")
        if uri not in saved:
            return LikeResult(
                "failed",
                "Spotify did not say if you like the song",
                shares_request=True,
            )
        failure = failures.get(uri)
        return failure.as_result() if failure else LikeResult("done")

    return [_result(song) for song in songs]


async def remove_songs(
    client: SpotifyAPIClient, likes: Sequence[LikeToRemove]
) -> list[LikeResult]:
    """Remove each song under every id that it has, with one result for each song.

    Raises:
        ConnectorActionRequiredError: If the user or the server's owner has to act.
    """
    uris = dict.fromkeys(track_uri(i) for like in likes for i in like.service_ids)
    failures = await _change(client, "DELETE", list(uris))

    def _result(like: LikeToRemove) -> LikeResult:
        if not like.service_ids:
            return LikeResult("unsendable")
        uris = [track_uri(i) for i in like.service_ids]
        failed = [failures[uri] for uri in uris if uri in failures]
        # One that can work the next time counts first, so that it is tried again.
        failure = min(failed, key=lambda f: f.for_good, default=None)
        return failure.as_result() if failure else LikeResult("done")

    return [_result(like) for like in likes]


async def check_songs(
    client: SpotifyAPIClient, songs: Sequence[Track]
) -> dict[UUID, bool]:
    """Whether each song is saved, by the song's own id.

    A song without a Spotify id is left out, and so is one whose request failed.
    """
    uris = _uris(songs)
    saved = await client.check_library_contains(list(dict.fromkeys(uris.values())))
    return {song: saved[uri] for song, uri in uris.items() if uri in saved}


def _uris(songs: Sequence[Track]) -> dict[UUID, str]:
    return {
        song.id: track_uri(spotify_id)
        for song in songs
        if (spotify_id := song.connector_track_identifiers.get("spotify"))
    }


async def _change(
    client: SpotifyAPIClient, method: Literal["PUT", "DELETE"], uris: Sequence[str]
) -> Mapping[str, _Failure]:
    """Change the library for these songs. Gives the ones that failed."""
    failures: dict[str, _Failure] = {}
    waiting = [*batched(uris, SpotifyConstants.LIBRARY_BATCH_SIZE, strict=False)]
    while waiting:
        batch = waiting.pop(0)
        try:
            await client.change_library(method, ",".join(batch))
        except httpx2.HTTPStatusError as error:
            status = error.response.status_code
            if status in _WRONG_SONG and len(batch) > 1:
                half = len(batch) // 2
                waiting[:0] = [batch[:half], batch[half:]]
                continue
            failure = _Failure(
                f"Spotify refused it (HTTP {status})",
                in_doubt=got_no_answer(error),
                shares_request=len(batch) > 1,
                for_good=status in _WRONG_SONG,
            )
        except httpx2.RequestError:
            failure = _Failure(
                "Spotify did not answer", in_doubt=True, shares_request=len(batch) > 1
            )
        else:
            continue
        logger.warning(
            "A change of the library failed",
            method=method,
            songs=len(batch),
            error=failure.error,
        )
        failures |= dict.fromkeys(batch, failure)
    if len(uris) >= _TOO_MANY_WRONG and len(failures) == len(uris):
        return {uri: evolve(f, for_good=False) for uri, f in failures.items()}
    return failures
