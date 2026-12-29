"""Spotify's playlist writes: create one, add songs at the end, edit it in place."""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from itertools import batched, groupby

from attrs import define
import httpx2

from src.config import get_logger, settings
from src.domain.entities.playlist import ConnectorPlaylist
from src.domain.exceptions import ConnectorActionRequiredError
from src.domain.playlist.edits import (
    PlaylistEdit,
    PlaylistEditType,
    PlaylistOpsOutcome,
    Sent,
    SentReport,
    SongsAdded,
)
from src.infrastructure.connectors._shared.playlist_writes import (
    UNREADABLE_ANSWER,
    add_in_batches,
    create_once,
    may_have_arrived,
    why_it_failed,
)
from src.infrastructure.connectors.spotify.client import SpotifyAPIClient
from src.infrastructure.connectors.spotify.conversions import (
    convert_spotify_playlist_to_connector,
)

logger = get_logger(__name__).bind(service="spotify_playlist_writes")


def _uri(song_id: str) -> str:
    return f"spotify:track:{song_id}"


def _as_requests(
    edits: Sequence[PlaylistEdit], most: int
) -> Iterator[list[PlaylistEdit]]:
    """Group the edits, in order, so that each group is one request.

    Songs added one after the other go together. So do the removals of a run, with all
    copies of a song in one request. A move goes alone.
    """
    for kind, run in groupby(edits, key=lambda edit: edit.type):
        match kind:
            case PlaylistEditType.ADD:
                # Neighbours have the same distance to their place in the run.
                placed = enumerate(run)
                for _, together in groupby(
                    placed, key=lambda at: at[1].position - at[0]
                ):
                    for batch in batched(together, most, strict=False):
                        yield [edit for _, edit in batch]
            case PlaylistEditType.REMOVE:
                copies: defaultdict[str, list[PlaylistEdit]] = defaultdict(list)
                for edit in run:
                    copies[edit.song_id].append(edit)
                for songs in batched(copies.values(), most, strict=False):
                    yield [edit for song in songs for edit in song]
            case PlaylistEditType.MOVE:
                yield from ([edit] for edit in run)


@define(slots=True)
class SpotifyPlaylistWrites:
    """Writes to the user's playlists, through the API client."""

    client: SpotifyAPIClient

    @property
    def _most(self) -> int:
        """The most songs that one request takes."""
        return settings.api.spotify_large_batch_size

    async def create_playlist(
        self, name: str, description: str, *, public: bool
    ) -> ConnectorPlaylist:
        """Create an empty playlist."""
        return convert_spotify_playlist_to_connector(
            await create_once(
                "spotify", self.client.create_playlist(name, description, public=public)
            )
        )

    async def add_songs(
        self, playlist_id: str, song_ids: Sequence[str], report: SentReport
    ) -> SongsAdded:
        """Add songs at the end, in the order given."""

        async def _add(batch: list[str]) -> str:
            return await self.client.playlist_add_items(
                playlist_id, [_uri(song_id) for song_id in batch]
            )

        return await add_in_batches(song_ids, self._most, _add, report)

    async def edit_playlist(
        self, playlist_id: str, edits: Sequence[PlaylistEdit], report: SentReport
    ) -> PlaylistOpsOutcome:
        """Make the edits in order. The first request that fails is the last one."""
        applied = 0
        snapshot_id: str | None = None
        for request in _as_requests(edits, self._most):
            report(Sent(applied, len(request)))
            try:
                snapshot_id = await self._send(playlist_id, request, snapshot_id)
            except ConnectorActionRequiredError:
                report(Sent(applied))
                raise
            except (httpx2.HTTPError, *UNREADABLE_ANSWER) as error:
                logger.warning(
                    "A playlist edit failed",
                    playlist_id=playlist_id,
                    applied=applied,
                    requested=len(edits),
                    exc_info=True,
                )
                report(Sent(applied, len(request) if may_have_arrived(error) else 0))
                return PlaylistOpsOutcome(applied, snapshot_id, why_it_failed(error))
            applied += len(request)
            report(Sent(applied))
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
                uris = dict.fromkeys(_uri(edit.song_id) for edit in request)
                return await self.client.playlist_remove_items(playlist_id, [*uris])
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
