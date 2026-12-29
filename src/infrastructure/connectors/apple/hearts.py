"""The user's hearts on Apple Music: read, set, take back and check them.

Apple lists them in the library playlist "Favorite Songs", without a date. A heart
is a rating of 1 on the song, and -1 is a dislike. ``API_NOTES.md`` says which of
this Apple documents, which it was seen to do, and what is inference.
"""

from collections.abc import Sequence
from http import HTTPStatus
from typing import Final
from uuid import UUID

import httpx2

from src.config import get_logger, settings
from src.domain.entities import Track
from src.domain.entities.likes import (
    LikedSong,
    LikeResult,
    LikesPage,
    LikeToRemove,
    RemovalResult,
)
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ServiceUnavailableError,
)
from src.infrastructure.connectors._shared.fan_out import bounded_fan_out
from src.infrastructure.connectors._shared.http_client import got_no_answer
from src.infrastructure.connectors.apple.client import (
    APPLE_SERVICE,
    AppleMusicAPIClient,
)
from src.infrastructure.connectors.apple.conversions import apple_connector_track
from src.infrastructure.connectors.apple.library_songs import read_entries
from src.infrastructure.connectors.apple.models import AppleMusicLibraryPlaylist
from src.infrastructure.connectors.apple.storefront import resolve_storefront

logger = get_logger(__name__).bind(service="apple_hearts")

# American and British English.
_PLAYLIST_NAMES: Final = frozenset({"favorite songs", "favourite songs"})
_NO_HEARTS: Final = LikesPage(total=0)
_DISLIKED: Final = -1
# The song itself is refused, whatever its rating: the sign-in still works, or the
# client would have raised.
_REFUSED_FOR_GOOD: Final = frozenset({HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND})
_LIKED: Final = 1
_NO_RATING_TOLD: Final = "Apple Music did not say how the song is rated"


async def read_hearts(client: AppleMusicAPIClient, cursor: str | None) -> LikesPage:
    """Read one page of the favorites playlist. The cursor is Apple's own link.

    A user without that playlist has no hearts.

    Raises:
        ServiceUnavailableError: If Apple gave no answer, or one without the songs
            that it says are there.
        ConnectorActionRequiredError: If the user has to sign in again, or if mixd
            can't tell which playlist holds the favorites.
    """
    playlist_id = "" if cursor else await _find_playlist(client)
    if playlist_id is None:
        return _NO_HEARTS
    page = await client.get_playlist_tracks(playlist_id, cursor)
    if page is None or (not page.data and (cursor or page.meta.total)):
        raise ServiceUnavailableError("Apple Music did not list your favorite songs")

    entries = await read_entries(client, page.data)
    songs = [apple_connector_track(entry.song) for entry in entries if entry.song]
    return LikesPage(
        [
            LikedSong(song)
            for song in {s.connector_track_identifier: s for s in songs}.values()
        ],
        cursor=page.next,
        # A playlist that answers 404 has no songs, and no total either.
        total=page.meta.total if page.data else 0,
        unreadable=sum(not entry.readable for entry in entries),
        empty=sum(entry.readable and entry.song is None for entry in entries),
    )


async def _find_playlist(client: AppleMusicAPIClient) -> str | None:
    """The id of the favorites playlist, or None if the user has none."""
    storefront = await client.get_storefront()
    if storefront is None:
        raise ServiceUnavailableError("Apple Music did not answer")
    # The name comes in the language that the request asks for.
    english = next(
        (
            tag
            for tag in storefront.attributes.supported_language_tags
            if tag.casefold().partition("-")[0] == "en"
        ),
        None,
    )
    playlists = await client.get_library_playlists(english)
    if playlists is None:
        raise ServiceUnavailableError("Apple Music did not list your playlists")

    def has_the_name(playlist: AppleMusicLibraryPlaylist) -> bool:
        return playlist.attributes.name.strip().casefold() in _PLAYLIST_NAMES

    fixed = [p for p in playlists if not p.attributes.can_edit]
    own = [p for p in fixed if not p.attributes.has_catalog]
    named = [p for p in own if has_the_name(p)]
    if len(named) == 1:
        return named[0].id
    if named:
        raise ConnectorActionRequiredError(
            APPLE_SERVICE,
            f"Apple Music has {len(named)} playlists named “Favorite Songs” that "
            "can't be edited, and mixd can't tell which one holds your favorites.",
        )
    if own or any(has_the_name(p) for p in fixed):
        raise ConnectorActionRequiredError(
            APPLE_SERVICE,
            "mixd can't tell which of your Apple Music playlists holds your "
            "favorites: none that can't be edited has the name “Favorite Songs”. "
            "If you have no favorites yet, give a song a heart and try again.",
        )
    return None


async def send_hearts(
    client: AppleMusicAPIClient, songs: Sequence[Track]
) -> list[LikeResult]:
    """Give each song a heart, with one result for each, in the order given.

    A song that the user dislikes there keeps that, and one that has a heart needs
    no second one. If Apple doesn't say which it is, the song has failed.
    Each call reads the stored sign-in again, so a disconnect ends an export.

    Raises:
        ConnectorActionRequiredError: If the user has to sign in again.
    """
    client.forget_sign_in()
    ids = _apple_ids(songs)
    ratings = await client.get_song_ratings(list(dict.fromkeys(ids.values())))

    async def _send(song: Track) -> LikeResult:
        apple_id = ids.get(song.id)
        if apple_id is None:
            return LikeResult("unsendable")
        if apple_id not in ratings:
            return LikeResult(
                "failed",
                _NO_RATING_TOLD,
                shares_request=True,
            )
        if ratings[apple_id] == _DISLIKED:
            return LikeResult("unsendable")
        if ratings[apple_id] == _LIKED:
            return LikeResult("liked")
        try:
            await client.like_song(apple_id)
        except httpx2.HTTPStatusError as error:
            status = error.response.status_code
            if status in _REFUSED_FOR_GOOD:
                return LikeResult("unsendable")
            return LikeResult(
                "failed",
                f"Apple Music refused it (HTTP {status})",
                may_be_there=got_no_answer(error),
            )
        except httpx2.RequestError:
            return LikeResult("failed", "Apple Music did not answer", may_be_there=True)
        except ServiceUnavailableError as error:
            return LikeResult("failed", str(error))
        return LikeResult("liked")

    return await bounded_fan_out(
        songs,
        _send,
        concurrency=settings.api.apple.concurrency,
        unwrap=(ConnectorActionRequiredError,),
    )


async def remove_hearts(
    client: AppleMusicAPIClient, likes: Sequence[LikeToRemove]
) -> list[RemovalResult]:
    """Take the heart from each id of a song, with one result for each song.

    Apple has one request that deletes a rating, whatever it says. So only an id that
    has a heart now is asked for: a dislike stays, and an id that Apple says nothing
    about has failed.

    Raises:
        ConnectorActionRequiredError: If the user has to sign in again.
    """
    client.forget_sign_in()
    ratings = await client.get_song_ratings(
        list(dict.fromkeys(apple_id for like in likes for apple_id in like.service_ids))
    )

    async def _remove(like: LikeToRemove) -> RemovalResult:
        if not like.service_ids:
            return RemovalResult("unsendable")
        if any(apple_id not in ratings for apple_id in like.service_ids):
            return RemovalResult("failed", _NO_RATING_TOLD, shares_request=True)
        try:
            for apple_id in like.service_ids:
                if ratings[apple_id] == _LIKED:
                    await client.unlike_song(apple_id)
        except httpx2.HTTPStatusError as error:
            return RemovalResult(
                "failed", f"Apple Music refused it (HTTP {error.response.status_code})"
            )
        except httpx2.RequestError:
            return RemovalResult("failed", "Apple Music did not answer")
        except ServiceUnavailableError as error:
            return RemovalResult("failed", str(error))
        return RemovalResult("removed")

    return await bounded_fan_out(
        likes,
        _remove,
        concurrency=settings.api.apple.concurrency,
        unwrap=(ConnectorActionRequiredError,),
    )


async def check_hearts(
    client: AppleMusicAPIClient, songs: Sequence[Track]
) -> dict[UUID, bool]:
    """Whether each song has a heart, by the song's own id.

    A song without an Apple id is left out, and so is one that Apple said nothing of.
    """
    ids = _apple_ids(songs)
    storefront = await resolve_storefront(client) if ids else None
    if storefront is None:
        return {}
    lookup = await client.get_songs_with_favorites(
        storefront, list(dict.fromkeys(ids.values()))
    )
    hearts = {song.id: song.attributes.in_favorites for song in lookup.songs}
    return {
        song: heart
        for song, apple_id in ids.items()
        if (heart := hearts.get(apple_id)) is not None
    }


def _apple_ids(songs: Sequence[Track]) -> dict[UUID, str]:
    return {
        song.id: apple_id
        for song in songs
        if (apple_id := song.connector_track_identifiers.get(APPLE_SERVICE))
    }
