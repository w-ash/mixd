"""A user's playlists as a service has them, for the contract suite and the push.

``SERVICE_PLAYLISTS`` builds each real connector over an API that answers from a
``RemotePlaylists``: a service with a playlist capability joins the shared cases with
one entry. ``FakePlaylistService`` is a connector of its own over the same state, for
the tests of the application.
"""

from collections.abc import Callable, Mapping, Sequence
import json
from typing import Final

from attrs import define, field
import httpx2
from tenacity import wait_none

from src.domain.entities import ConnectorPlaylist, ConnectorTrack
from src.domain.entities.connector import Capability
from src.domain.entities.playlist import ConnectorPlaylistItem
from src.domain.exceptions import PlaylistMayExistError
from src.domain.playlist.edits import (
    PlaylistEdit,
    PlaylistEditType,
    PlaylistOpsOutcome,
    SongsAdded,
)
from src.infrastructure.connectors.protocols import ConnectorConfig
from src.infrastructure.connectors.spotify import SpotifyConnector
from tests.fixtures.factories import make_connector_track

# An entry that the service shows without a song.
UNREADABLE: Final = "?"


@define
class RemotePlaylists:
    """The playlists of one account: the ids of their songs, by the playlist's id."""

    songs: dict[str, list[str]] = field(factory=dict)
    names: dict[str, str] = field(factory=dict)
    # The kind of each write that arrived, in order.
    writes: list[str] = field(factory=list)
    # The writes, counted from 1, that work but get no answer.
    unanswered: frozenset[int] = frozenset()
    # The writes that the service refuses.
    refused: frozenset[int] = frozenset()
    # The writes that it turns away because there were too many.
    throttled: frozenset[int] = frozenset()

    def create(self, name: str) -> str:
        """Create an empty playlist and give its id."""
        playlist_id = f"new{len(self.songs) + 1}"
        self.songs[playlist_id] = []
        self.names[playlist_id] = name
        return playlist_id


def _spotify(remote: RemotePlaylists) -> SpotifyConnector:
    base = "https://api.spotify.com/v1"

    def entry(song_id: str) -> dict[str, object]:
        if song_id == UNREADABLE:
            return {"item": None}
        song = {
            "id": song_id,
            "name": f"Song {song_id}",
            "artists": [{"id": "a1", "name": "Radiohead"}],
            "duration_ms": 200_000,
        }
        return {"item": song, "added_at": "2026-01-01T00:00:00Z"}

    def page(playlist_id: str, start: int) -> dict[str, object]:
        songs = remote.songs[playlist_id]
        end = start + 100
        return {
            "href": f"{base}/playlists/{playlist_id}/items",
            "total": len(songs),
            "next": f"{base}/playlists/{playlist_id}/items?offset={end}"
            if end < len(songs)
            else None,
            "items": [entry(song_id) for song_id in songs[start:end]],
        }

    def playlist(playlist_id: str, items: dict[str, object]) -> dict[str, object]:
        return {
            "id": playlist_id,
            "name": remote.names.get(playlist_id, playlist_id),
            "owner": {"id": "me"},
            "snapshot_id": f"v{len(remote.writes)}",
            "items": items,
        }

    def write(request: httpx2.Request, path: Sequence[str]) -> dict[str, object]:
        body = json.loads(request.content)
        if path == ["me", "playlists"]:
            remote.writes.append("create")
            playlist_id = remote.create(body["name"])
            return playlist(playlist_id, page(playlist_id, 0))
        songs = remote.songs[path[1]]
        match request.method:
            case "POST":
                remote.writes.append("add")
                assert len(body["uris"]) <= 100
                at = body.get("position", len(songs))
                assert 0 <= at <= len(songs)
                songs[at:at] = [
                    uri.removeprefix("spotify:track:") for uri in body["uris"]
                ]
            case "DELETE":
                remote.writes.append("remove")
                assert len(body["items"]) <= 100
                gone = {
                    at: item["uri"]
                    for item in body["items"]
                    for at in item["positions"]
                }
                for at, uri in gone.items():
                    assert uri == f"spotify:track:{songs[at]}"
                songs[:] = [song for at, song in enumerate(songs) if at not in gone]
            case _:
                # https://developer.spotify.com/documentation/web-api/reference/
                # reorder-or-replace-playlists-items: ``insert_before`` counts in the
                # list before the move.
                remote.writes.append("move")
                start, before = body["range_start"], body["insert_before"]
                assert 0 <= before <= len(songs)
                song = songs.pop(start)
                songs.insert(before - 1 if before > start else before, song)
        return {"snapshot_id": f"v{len(remote.writes)}"}

    def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/v1/").split("/")
        if request.method == "GET":
            if path == ["me"]:
                return httpx2.Response(200, json={"id": "me"})
            if path == ["me", "playlists"]:
                found = [
                    playlist(p, {"total": len(s)}) for p, s in remote.songs.items()
                ]
                return httpx2.Response(200, json={"items": found, "next": None})
            if path[1] not in remote.songs:
                return httpx2.Response(404, json={})
            if path[-1] == "items":
                start = int(request.url.params["offset"])
                return httpx2.Response(200, json=page(path[1], start))
            return httpx2.Response(200, json=playlist(path[1], page(path[1], 0)))
        number = len(remote.writes) + 1
        if number in remote.throttled:
            remote.writes.append("throttled")
            return httpx2.Response(429, headers={"Retry-After": "0"}, json={})
        if number in remote.refused:
            remote.writes.append("refused")
            return httpx2.Response(400, json={"error": {"message": "no"}})
        done = write(request, path)
        if number in remote.unanswered:
            raise httpx2.ReadTimeout("slow", request=request)
        return httpx2.Response(201, json=done)

    connector = SpotifyConnector()
    client = connector.client
    client._retry_policy.wait = wait_none()
    client._client = httpx2.AsyncClient(
        base_url=base, transport=httpx2.MockTransport(answer)
    )
    return connector


SERVICE_PLAYLISTS: Final[Mapping[str, Callable[[RemotePlaylists], object]]] = {
    "spotify": _spotify,
}


class FakePlaylistService:
    """A connector that reads, fills and edits the playlists of a ``RemotePlaylists``.

    A song goes by its id everywhere. ``isrcs`` says which ISRC an id has.
    """

    def __init__(self, remote: RemotePlaylists, name: str = "newfm") -> None:
        self.remote = remote
        self.name = name
        self.isrcs: dict[str, str] = {}
        # What was asked of the service, in order.
        self.asked: list[str] = []
        # What the next write raises.
        self.error: Exception | None = None
        self.batch_size = 100
        self.gives_payloads = True

    async def fetch_user_playlists(self) -> list[ConnectorPlaylist]:
        self.asked.append("list")
        return [
            self._playlist(playlist_id, tracks_known=False)
            for playlist_id in self.remote.songs
        ]

    def _playlist(self, playlist_id: str, *, tracks_known: bool) -> ConnectorPlaylist:
        return ConnectorPlaylist(
            connector_name=self.name,
            connector_playlist_identifier=playlist_id,
            name=self.remote.names.get(playlist_id, playlist_id),
            tracks_known=tracks_known,
            items=[
                self._item(song_id, position)
                for position, song_id in enumerate(self.remote.songs[playlist_id])
                if song_id != UNREADABLE
            ]
            if tracks_known
            else [],
        )

    def _item(self, song_id: str, position: int) -> ConnectorPlaylistItem:
        extras: dict[str, object] = {
            "track_name": f"Song {song_id}",
            "artist_names": ["Radiohead"],
        }
        if self.gives_payloads:
            extras["full_track_data"] = {"id": song_id}
        return ConnectorPlaylistItem(song_id, position, extras=extras)

    async def get_playlist(
        self, playlist_id: str, *, on_page: object = None
    ) -> ConnectorPlaylist:
        self.asked.append("read")
        return self._playlist(playlist_id, tracks_known=True)

    def parse_playlist_identifier(self, raw_input: str) -> str:
        return raw_input.rpartition("/")[2]

    def convert_track_to_connector(
        self, track_data: Mapping[str, object]
    ) -> ConnectorTrack:
        song_id = str(track_data["id"])
        return make_connector_track(
            song_id, self.name, title=f"Song {song_id}", isrc=self.isrcs.get(song_id)
        )

    def _write(self, kind: str) -> str | None:
        """Note a write. Gives the reason why it fails, or None."""
        if self.error is not None:
            raise self.error
        self.asked.append(kind)
        self.remote.writes.append(kind)
        number = len(self.remote.writes)
        if number in self.remote.refused:
            return "it answered with an error (400)"
        return "it gave no answer" if number in self.remote.unanswered else None

    async def create_playlist(self, name: str, description: str) -> str:
        if self._write("create"):
            raise PlaylistMayExistError("New FM")
        return self.remote.create(name)

    async def add_songs(self, playlist_id: str, song_ids: Sequence[str]) -> SongsAdded:
        for added in range(0, len(song_ids), self.batch_size):
            batch = song_ids[added : added + self.batch_size]
            error = self._write("add")
            in_doubt = len(self.remote.writes) in self.remote.unanswered
            if error is None or in_doubt:
                self.remote.songs[playlist_id].extend(batch)
            if error is not None:
                return SongsAdded(added, len(batch) if in_doubt else 0, error)
        return SongsAdded(len(song_ids))

    async def edit_playlist(
        self, playlist_id: str, edits: Sequence[PlaylistEdit]
    ) -> PlaylistOpsOutcome:
        songs = self.remote.songs[playlist_id]
        for applied, edit in enumerate(edits):
            if error := self._write(edit.type.value):
                return PlaylistOpsOutcome(applied, error=error)
            if edit.type is not PlaylistEditType.ADD:
                at = edit.position if edit.from_position is None else edit.from_position
                assert songs.pop(at) == edit.song_id
            if edit.type is not PlaylistEditType.REMOVE:
                songs.insert(edit.position, edit.song_id)
        return PlaylistOpsOutcome(len(edits), snapshot_id="after")

    async def update_playlist_metadata(
        self, playlist_id: str, metadata_updates: dict[str, str]
    ) -> None:
        _ = self._write("rename")
        self.remote.names[playlist_id] = metadata_updates["name"]


def fake_playlists_config(
    service: FakePlaylistService,
    capabilities: frozenset[Capability] = frozenset({
        "playlist_import",
        "playlist_export",
    }),
) -> ConnectorConfig:
    """What a connector package would declare for this service."""
    return {
        "factory": lambda: service,
        "metrics": {},
        "display_name": "New FM",
        "category": "streaming",
        "auth_method": "none",
        "capabilities": capabilities,
        "build_auth_url": None,
    }
