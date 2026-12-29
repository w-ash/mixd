"""The playlists of the user's Apple Music library: read them, create and fill one.

Apple has no call that removes, moves or renames, so nothing here can be taken back.
``API_NOTES.md`` says what Apple documents, and what waits for an answer of Apple's.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from http import HTTPStatus
import re
from typing import Final

from attrs import define, evolve, field
import httpx2

from src.config import get_logger
from src.domain.entities import ConnectorPlaylist
from src.domain.entities.playlist import ConnectorPlaylistItem
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import PlaylistAccessRefusedError, ServiceUnavailableError
from src.domain.playlist.edits import SentReport, SongsAdded
from src.infrastructure.connectors._shared.playlist_reads import report_page
from src.infrastructure.connectors._shared.playlist_writes import (
    add_in_batches,
    create_once,
)
from src.infrastructure.connectors.apple.client import (
    APPLE_SERVICE,
    AppleMusicAPIClient,
)
from src.infrastructure.connectors.apple.conversions import (
    apple_connector_playlist,
    apple_connector_track,
    apple_song_payload,
    playlist_metadata,
)
from src.infrastructure.connectors.apple.library_songs import (
    LibraryEntry,
    read_entries,
)
from src.infrastructure.connectors.apple.models import (
    AppleMusicPlaylistTracksResponse,
)
from src.infrastructure.connectors.apple.storefront import resolve_storefront

logger = get_logger(__name__).bind(service="apple_playlists")

# Apple documents no limit for one request, and takes this many.
_SONGS_PER_REQUEST: Final = 100
# Seconds before each further look for songs that were sent: a minute in all.
_LOOK_AGAIN_AFTER: Final = (1, 2, 4, 8, 15, 30)
_PLAYLIST_ID: Final = re.compile(
    r"(?:https?://music\.apple\.com/(?:[a-z]{2}/)?library/playlist/)?"
    r"(p\.[0-9A-Za-z]+)(?:[?#].*)?"
)


def parse_playlist_id(raw_input: str) -> str:
    """The id that a playlist has in the user's library.

    Raises:
        ValueError: If the input doesn't hold one. The link that Apple shares has
            another id, which the library's calls don't take.
    """
    match = _PLAYLIST_ID.fullmatch(raw_input.strip())
    if match is None:
        raise ValueError(
            "This doesn't say which playlist of your Apple Music library is meant. A"
            " link that Apple Music shares doesn't either, so pick the playlist from"
            ' the list, or use its ID there, which begins with "p."'
        )
    return match.group(1)


def _item(entry: LibraryEntry, position: int) -> ConnectorPlaylistItem | None:
    """An entry in its place, or None for one that says nothing.

    One without a catalog song carries no payload, so that mixd stores no Apple song
    for it. Its id is the library's, which no write can send.
    """
    if entry.song is not None:
        song = apple_connector_track(entry.song)
        return ConnectorPlaylistItem(
            song.connector_track_identifier,
            position,
            extras={
                "track_name": song.title,
                "artist_names": [credit.credited_name for credit in song.artists],
                "full_track_data": apple_song_payload(entry.song),
            },
        )
    library_id = entry.raw.get("id")
    if not isinstance(library_id, str):
        return None
    attributes = entry.raw.get("attributes")
    shown: JsonDict = attributes if isinstance(attributes, dict) else {}
    artist = shown.get("artistName")
    names: list[JsonValue] = [artist] if artist else []
    return ConnectorPlaylistItem(
        library_id,
        position,
        extras={"track_name": shown.get("name"), "artist_names": names},
    )


@define(slots=True)
class ApplePlaylists:
    """The user's library playlists, through the API client."""

    client: AppleMusicAPIClient
    # The playlists that were created through this object, and hold no song yet.
    _new: set[str] = field(init=False, factory=set)

    async def list_all(self) -> list[ConnectorPlaylist]:
        """List every playlist, without songs."""
        playlists = await self.client.get_library_playlists()
        if playlists is None:
            raise ServiceUnavailableError(
                "Apple Music did not list your playlists. Try again later."
            )
        return [apple_connector_playlist(playlist) for playlist in playlists]

    async def read(
        self,
        playlist_id: str,
        on_page: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> ConnectorPlaylist:
        """Read a playlist with every entry, each song as the catalog has it.

        Raises:
            PlaylistAccessRefusedError: If the library has no such playlist.
            ServiceUnavailableError: If Apple didn't give all of it.
        """
        found = await self.client.get_library_playlist(playlist_id)
        if found is None:
            raise ServiceUnavailableError(
                "Apple Music did not return the playlist. Try again later."
            )
        playlist = apple_connector_playlist(found)
        page = await self._page(playlist)
        total = page.meta.total
        if not page.data and not self._has_no_songs(playlist_id, total):
            return evolve(playlist, maybe_empty=True)

        items: list[ConnectorPlaylistItem] = []
        read = 0
        while True:
            for entry in await read_entries(self.client, page.data):
                if item := _item(entry, read):
                    items.append(item)
                read += 1
            await report_page(on_page, read, max(read, total or 0))
            if page.next is None:
                break
            page = await self._page(playlist, page.next)
        if read < (total or 0):
            # A short list would read as songs that the user took out.
            raise _cut_short(playlist)
        return evolve(playlist, items=items, track_count=read, tracks_known=True)

    async def _page(
        self, playlist: ConnectorPlaylist, cursor: str | None = None
    ) -> AppleMusicPlaylistTracksResponse:
        page = await self.client.get_playlist_tracks(
            playlist.connector_playlist_identifier, cursor
        )
        if page is None or (cursor is not None and not page.data):
            raise _cut_short(playlist)
        return page

    def _has_no_songs(self, playlist_id: str, total: int | None) -> bool:
        """What an answer without an entry says of a playlist.

        A playlist that was just created can answer 404. On any other one a 404 leaves
        open whether there are songs.
        """
        return total == 0 or playlist_id in self._new

    async def create(
        self, name: str, description: str, *, public: bool
    ) -> ConnectorPlaylist:
        """Create an empty playlist."""
        self.client.forget_sign_in()
        made = await create_once(
            APPLE_SERVICE,
            self.client.create_library_playlist(name, description, public=public),
        )
        self._new.add(made.id)
        return ConnectorPlaylist(
            connector_name=APPLE_SERVICE,
            connector_playlist_identifier=made.id,
            name=name,
            description=description or None,
            is_public=public,
            raw_metadata=playlist_metadata(made.attributes.play_params),
            tracks_known=False,
        )

    async def has_songs(self, song_ids: Sequence[str]) -> dict[str, bool]:
        """Whether the catalog has each song. One without an answer is left out."""
        storefront = await resolve_storefront(self.client) if song_ids else None
        if storefront is None:
            return {}
        ids = list(dict.fromkeys(song_ids))
        lookup = await self.client.get_songs_by_ids(storefront, ids)
        known = {song.id for song in lookup.songs}
        unanswered = set(lookup.failed_values)
        return {
            song_id: song_id in known for song_id in ids if song_id not in unanswered
        }

    async def add(
        self, playlist_id: str, song_ids: Sequence[str], report: SentReport
    ) -> SongsAdded:
        """Add songs at the end, in order, and wait until the playlist shows them.

        A run that read the playlist before it shows them would add them again. A new
        playlist can answer 404 at first: then nothing was written, and the songs go
        out again until it is there.
        """
        before = await self._entries_shown(playlist_id)
        if before is None:
            return SongsAdded(0, error="it didn't say how many are in the playlist")

        async def _add(batch: list[str]) -> None:
            # A disconnect ends the write.
            self.client.forget_sign_in()
            await self.client.add_to_library_playlist(playlist_id, batch)
            self._new.discard(playlist_id)

        async def _add_once_it_is_there(batch: list[str]) -> None:
            try:
                return await _add(batch)
            except httpx2.HTTPStatusError as error:
                if not self._is_not_there_yet(playlist_id, error):
                    raise
                refusal = error
            for seconds in _LOOK_AGAIN_AFTER:
                await asyncio.sleep(seconds)
                if not await self._can_be_read(playlist_id):
                    continue
                try:
                    return await _add(batch)
                except httpx2.HTTPStatusError as error:
                    if not self._is_not_there_yet(playlist_id, error):
                        raise
            raise refusal

        outcome = await add_in_batches(
            song_ids, _SONGS_PER_REQUEST, _add_once_it_is_there, report
        )
        sent = song_ids[: outcome.added + outcome.may_be_there]
        # Apple may keep one of two equal songs, so each has to show once.
        enough = before + len(set(sent))
        shown = await self._wait_for(playlist_id, enough)
        if shown >= enough or outcome.may_be_there:
            return outcome
        failed = f"{outcome.error}, and " if outcome.error else ""
        lacking = min(len(set(sent)), enough - shown)
        return evolve(outcome, error=f"{failed}it doesn't show {lacking} of them yet")

    def _is_not_there_yet(
        self, playlist_id: str, error: httpx2.HTTPStatusError
    ) -> bool:
        """True when Apple doesn't know a playlist yet that it has just created."""
        return (
            playlist_id in self._new
            and error.response.status_code == HTTPStatus.NOT_FOUND
        )

    async def _can_be_read(self, playlist_id: str) -> bool:
        try:
            return await self.client.get_library_playlist(playlist_id) is not None
        except PlaylistAccessRefusedError, ValueError:
            return False

    async def _wait_for(self, playlist_id: str, entries: int) -> int:
        """How many entries Apple shows, once it is so many or after the last look."""
        shown = await self._entries_shown(playlist_id) or 0
        for seconds in _LOOK_AGAIN_AFTER:
            if shown >= entries:
                break
            await asyncio.sleep(seconds)
            shown = await self._entries_shown(playlist_id) or 0
        return shown

    async def _entries_shown(self, playlist_id: str) -> int | None:
        """How many entries Apple shows in a playlist, or None if it doesn't say."""
        try:
            page = await self.client.get_playlist_tracks(playlist_id)
        except ValueError:
            logger.warning(
                "Apple's answer about a playlist can't be read", exc_info=True
            )
            return None
        if page is None:
            return None
        if page.meta.total is not None:
            return page.meta.total
        return None if page.next else len(page.data)


def _cut_short(playlist: ConnectorPlaylist) -> ServiceUnavailableError:
    return ServiceUnavailableError(
        f"Apple Music returned only a part of the playlist '{playlist.name}'."
        " Try again later."
    )
