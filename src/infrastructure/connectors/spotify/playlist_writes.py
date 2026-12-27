"""Spotify's playlist writes: create one, add songs at the end, edit it in place."""

from collections import defaultdict
from collections.abc import Iterator, Sequence

from attrs import define
import httpx2

from src.config import get_logger, settings
from src.domain.playlist.edits import (
    PlaylistEdit,
    PlaylistEditType,
    PlaylistOpsOutcome,
    SongsAdded,
)
from src.infrastructure.connectors._shared.playlist_writes import (
    add_in_batches,
    create_once,
    why_it_failed,
)
from src.infrastructure.connectors.spotify.client import SpotifyAPIClient

logger = get_logger(__name__).bind(service="spotify_playlist_writes")


def _uri(song_id: str) -> str:
    return f"spotify:track:{song_id}"


def _fits(request: Sequence[PlaylistEdit], edit: PlaylistEdit, most: int) -> bool:
    """True when the edit can go out with the ones before it, in one request.

    Songs added one after the other are one request. So are removals that run from
    the back: Spotify counts all their positions before it removes the first.
    """
    before = request[-1]
    if edit.type is not before.type or len(request) >= most:
        return False
    match edit.type:
        case PlaylistEditType.ADD:
            return edit.position == before.position + 1
        case PlaylistEditType.REMOVE:
            return edit.position < before.position
        case PlaylistEditType.MOVE:
            return False


def _as_requests(
    edits: Sequence[PlaylistEdit], most: int
) -> Iterator[list[PlaylistEdit]]:
    request: list[PlaylistEdit] = []
    for edit in edits:
        if request and not _fits(request, edit, most):
            yield request
            request = []
        request.append(edit)
    if request:
        yield request


@define(slots=True)
class SpotifyPlaylistWrites:
    """Writes to the user's playlists, through the API client."""

    client: SpotifyAPIClient

    @property
    def _most(self) -> int:
        """The most songs that one request takes."""
        return settings.api.spotify_large_batch_size

    async def create_playlist(self, name: str, description: str) -> str:
        """Create an empty playlist and give its id."""

        async def _create() -> str:
            return (await self.client.create_playlist(name, description)).id

        return await create_once("spotify", _create())

    async def add_songs(self, playlist_id: str, song_ids: Sequence[str]) -> SongsAdded:
        """Add songs at the end, in the order given."""

        async def _add(batch: list[str]) -> str:
            return await self.client.playlist_add_items(
                playlist_id, [_uri(song_id) for song_id in batch]
            )

        return await add_in_batches(song_ids, self._most, _add)

    async def edit_playlist(
        self, playlist_id: str, edits: Sequence[PlaylistEdit]
    ) -> PlaylistOpsOutcome:
        """Make the edits in order. The first request that fails is the last one."""
        applied = 0
        snapshot_id: str | None = None
        for request in _as_requests(edits, self._most):
            try:
                snapshot_id = await self._send(playlist_id, request, snapshot_id)
            except httpx2.HTTPError as error:
                logger.warning(
                    "A playlist edit failed",
                    playlist_id=playlist_id,
                    applied=applied,
                    requested=len(edits),
                    exc_info=True,
                )
                return PlaylistOpsOutcome(applied, snapshot_id, why_it_failed(error))
            applied += len(request)
        return PlaylistOpsOutcome(applied, snapshot_id)

    async def _send(
        self, playlist_id: str, request: Sequence[PlaylistEdit], snapshot_id: str | None
    ) -> str:
        """Send edits that fit in one request, and give the playlist's new snapshot."""
        first = request[0]
        match first.type:
            case PlaylistEditType.ADD:
                return await self.client.playlist_add_items(
                    playlist_id,
                    [_uri(edit.song_id) for edit in request],
                    first.position,
                )
            case PlaylistEditType.REMOVE:
                positions: defaultdict[str, list[int]] = defaultdict(list)
                for edit in request:
                    positions[_uri(edit.song_id)].append(edit.position)
                return await self.client.playlist_remove_items(
                    playlist_id, positions, snapshot_id
                )
            case PlaylistEditType.MOVE:
                stood = (
                    first.position
                    if first.from_position is None
                    else first.from_position
                )
                # Spotify counts the place in the list that still has the song in it.
                insert_before = first.position + (first.position > stood)
                return await self.client.playlist_reorder_item(
                    playlist_id, stood, insert_before, snapshot_id
                )
