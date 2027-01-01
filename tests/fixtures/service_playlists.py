"""A user's playlists as a service has them, for the contract suite and the push.

``SERVICE_PLAYLISTS`` builds each real connector over an API that answers from a
``RemotePlaylists``: a service with a playlist capability joins the shared cases with
one entry. ``FakePlaylistService`` is a connector of its own over the same state, for
the tests of the application.
"""

from collections.abc import Callable, Mapping, Sequence
import json
from typing import Final
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID
from zlib import crc32

from attrs import define, evolve, field
import httpx2
from tenacity import wait_none

from src.domain.entities import ConnectorPlaylist, ConnectorTrack
from src.domain.entities.connector import Capability
from src.domain.entities.playlist import ConnectorPlaylistItem
from src.domain.entities.track import Track
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ConnectorSyncError,
    PlaylistMayExistError,
)
from src.domain.matching.types import (
    MatchFailure,
    MatchFailureReason,
    MatchResult,
    ProviderMatchResult,
)
from src.domain.playlist.edits import (
    PlaylistEdit,
    PlaylistEditType,
    PlaylistOpsOutcome,
    Sent,
    SentReport,
    SongsAdded,
    nobody_asked,
)
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.apple.connector import AppleMusicConnector
from src.infrastructure.connectors.protocols import ConnectorConfig
from src.infrastructure.connectors.spotify import SpotifyConnector
from tests.fixtures.connector_transport import FakeTokenStorage
from tests.fixtures.factories import make_connector_track

# An entry that the service shows without a song.
UNREADABLE: Final = "?"
# A file of the user's own, which is no song of the service's. So is every other id
# that begins with "i.".
OWN_FILE: Final = "i.mine"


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
    # The writes that work, with an answer that says that the service broke.
    broken: frozenset[int] = frozenset()
    # The writes that work, with an answer that says nothing.
    garbled: frozenset[int] = frozenset()
    # The playlists that take no songs, on a service that says so.
    closed: frozenset[str] = frozenset()
    # The songs that have left the service, on one that is asked before a write.
    gone: frozenset[str] = frozenset()
    # The id under which it shows a song that was added by another one.
    shown_as: dict[str, str] = field(factory=dict)
    # The ISRC of a song, by its id. The others have one of their own.
    isrcs: dict[str, str] = field(factory=dict)
    # How many reads after a write still show the playlist as it was.
    late: int = 0
    # It keeps one of two equal songs.
    keeps_one: bool = False
    # The playlists that were made public.
    public: set[str] = field(factory=set)
    # The songs that an entry shows without a name.
    nameless: frozenset[str] = frozenset()
    # Answers a request in place of the service, or lets it through with None.
    intercept: Callable[[httpx2.Request], httpx2.Response | None] = lambda _: None

    def create(self, name: str, prefix: str = "") -> str:
        """Create an empty playlist and give its id."""
        playlist_id = f"{prefix}new{len(self.songs) + 1}"
        self.songs[playlist_id] = []
        self.names[playlist_id] = name
        return playlist_id

    def isrc(self, song_id: str) -> str:
        """The ISRC of a song."""
        return self.isrcs.get(song_id) or f"GBAYE{crc32(song_id.encode()) % 10**7:07d}"

    def answer_a_write(
        self,
        request: httpx2.Request,
        write: Callable[[httpx2.Request, Sequence[str]], httpx2.Response],
    ) -> httpx2.Response:
        """What becomes of the next write: done, lost, refused or turned away."""
        number = len(self.writes) + 1
        if number in self.throttled:
            self.writes.append("throttled")
            return httpx2.Response(429, headers={"Retry-After": "0"}, json={})
        if number in self.refused:
            self.writes.append("refused")
            return httpx2.Response(400, json={"error": {"message": "no"}})
        done = write(request, request.url.path.split("/"))
        if number in self.unanswered:
            raise httpx2.ReadTimeout("slow", request=request)
        if number in self.broken:
            return httpx2.Response(502, json={})
        return httpx2.Response(201, json={}) if number in self.garbled else done


def _spotify(remote: RemotePlaylists) -> SpotifyConnector:
    base = "https://api.spotify.com/v1"

    def entry(song_id: str) -> dict[str, object]:
        if song_id == UNREADABLE:
            return {"item": None}
        if song_id.startswith("i."):
            # https://developer.spotify.com/documentation/web-api/concepts/playlists
            file = {
                "id": None,
                "uri": "spotify:local:Me:Tapes:Demo:180",
                "name": "Demo",
                "artists": [{"id": None, "name": "Me"}],
                "album": {"id": None, "name": "Tapes"},
                "is_local": True,
            }
            return {"item": file, "is_local": True}
        song = {
            "id": song_id,
            "name": f"Song {song_id}",
            "artists": [{"id": "a1", "name": "Radiohead"}],
            "album": {"id": "al1", "name": "Pablo Honey"},
            "external_ids": {"isrc": remote.isrc(song_id)},
            "disc_number": 1,
            "track_number": 7,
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

    def write(request: httpx2.Request, path: Sequence[str]) -> httpx2.Response:
        body = json.loads(request.content)
        if path[-2:] == ["me", "playlists"]:
            remote.writes.append("create")
            playlist_id = remote.create(body["name"])
            if body["public"]:
                remote.public.add(playlist_id)
            return httpx2.Response(
                201, json=playlist(playlist_id, page(playlist_id, 0))
            )
        songs = remote.songs[path[3]]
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
                # https://developer.spotify.com/documentation/web-api/reference/
                # remove-items-playlist: an item is named by its URI alone, and all
                # its copies go.
                assert {key for item in body["items"] for key in item} == {"uri"}
                gone = [item["uri"] for item in body["items"]]
                assert len(gone) == len(set(gone))
                songs[:] = [s for s in songs if f"spotify:track:{s}" not in gone]
            case _:
                # https://developer.spotify.com/documentation/web-api/reference/
                # reorder-or-replace-playlists-items: ``insert_before`` counts in the
                # list before the move.
                remote.writes.append("move")
                start, before = body["range_start"], body["insert_before"]
                assert 0 <= before <= len(songs)
                song = songs.pop(start)
                songs.insert(before - 1 if before > start else before, song)
        return httpx2.Response(201, json={"snapshot_id": f"v{len(remote.writes)}"})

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
        return remote.answer_a_write(request, write)

    connector = SpotifyConnector()
    client = connector.client
    client._retry_policy.wait = wait_none()
    client._client = httpx2.AsyncClient(
        base_url=base, transport=httpx2.MockTransport(answer)
    )
    return connector


def _apple(remote: RemotePlaylists) -> AppleMusicConnector:
    library = "/v1/me/library/playlists"
    # What it shows of each playlist, and for how many more reads.
    before: dict[str, tuple[list[str], int]] = {}

    def attributes(song_id: str) -> dict[str, object]:
        return {
            "name": f"Song {song_id}",
            "artistName": "Radiohead",
            "albumName": "Pablo Honey",
            "durationInMillis": 200_000,
        }

    def entry(song_id: str) -> dict[str, object]:
        if song_id == UNREADABLE:
            return {"type": "library-songs"}
        own = song_id.startswith("i.")
        library_id = song_id if own else f"i.{song_id}"
        shown = attributes(song_id)
        if song_id in remote.nameless:
            del shown["name"]
        play = {"id": library_id, "isLibrary": True}
        if not own:
            play["catalogId"] = song_id
        return {
            "id": library_id,
            "type": "library-songs",
            "attributes": shown | {"playParams": play},
        }

    def in_catalog(song_id: str) -> dict[str, object]:
        known = {"isrc": remote.isrc(song_id), "discNumber": 1, "trackNumber": 7}
        return {
            "id": song_id,
            "type": "songs",
            "attributes": attributes(song_id) | known,
            "relationships": {"albums": {"data": [{"id": "al1", "type": "albums"}]}},
        }

    def playlist(playlist_id: str) -> dict[str, object]:
        play = {"id": playlist_id, "isLibrary": True, "kind": "playlist"}
        if playlist_id in remote.public:
            play["globalId"] = f"pl.u-{playlist_id.removeprefix('p.')}"
        return {
            "id": playlist_id,
            "type": "library-playlists",
            "attributes": {
                "name": remote.names.get(playlist_id, playlist_id),
                "canEdit": playlist_id not in remote.closed,
                "hasCatalog": False,
                "isPublic": playlist_id in remote.public,
                "playParams": play,
            },
        }

    def tracks(playlist_id: str, start: int) -> httpx2.Response:
        songs, reads = before.get(playlist_id, ([], 0))
        if reads:
            before[playlist_id] = (songs, reads - 1)
        else:
            songs = remote.songs[playlist_id]
        if not songs:
            return httpx2.Response(404, json={"errors": [{"status": "404"}]})
        end = start + 100
        path = f"{library}/{playlist_id}/tracks"
        more = {"next": f"{path}?offset={end}"} if end < len(songs) else {}
        found = [entry(song_id) for song_id in songs[start:end]]
        return httpx2.Response(
            200, json={"data": found, "meta": {"total": len(songs)}} | more
        )

    def catalog(request: httpx2.Request) -> httpx2.Response:
        ids = [i for i in request.url.params.get("ids", "").split(",") if i]
        assert len(ids) <= 300
        assert not any(song_id.startswith("i.") for song_id in ids)
        found = [in_catalog(i) for i in dict.fromkeys(ids) if i not in remote.gone]
        return httpx2.Response(200, json={"data": found})

    def write(request: httpx2.Request, path: Sequence[str]) -> httpx2.Response:
        body = json.loads(request.content)
        if request.url.path == library:
            remote.writes.append("create")
            playlist_id = remote.create(body["attributes"]["name"], "p.")
            if body["attributes"].get("isPublic"):
                remote.public.add(playlist_id)
            return httpx2.Response(201, json={"data": [playlist(playlist_id)]})
        playlist_id = path[-2]
        remote.writes.append("add")
        assert playlist_id not in remote.closed
        assert {song["type"] for song in body["data"]} == {"songs"}
        ids = [song["id"] for song in body["data"]]
        assert remote.gone.isdisjoint(ids)
        songs = remote.songs[playlist_id]
        before[playlist_id] = ([*songs], remote.late)
        songs.extend(remote.shown_as.get(song_id, song_id) for song_id in ids)
        if remote.keeps_one:
            songs[:] = dict.fromkeys(songs)
        return httpx2.Response(204)

    def answer(request: httpx2.Request) -> httpx2.Response:
        if instead := remote.intercept(request):
            return instead
        path = request.url.path
        if request.method == "POST":
            return remote.answer_a_write(request, write)
        if path == "/v1/catalog/us/songs":
            return catalog(request)
        if path == library:
            return httpx2.Response(
                200,
                json={"data": [playlist(playlist_id) for playlist_id in remote.songs]},
            )
        playlist_id = path.removeprefix(f"{library}/").removesuffix("/tracks")
        if playlist_id not in remote.songs:
            return httpx2.Response(404, json={"errors": [{"status": "404"}]})
        if path.endswith("/tracks"):
            return tracks(playlist_id, int(request.url.params.get("offset", 0)))
        return httpx2.Response(200, json={"data": [playlist(playlist_id)]})

    connector = AppleMusicConnector()
    client = connector.client
    client.cached_storefront = "us"
    client._retry_policy.wait = wait_none()
    client._storage = FakeTokenStorage(StoredToken(access_token="mut"))
    client._client = httpx2.AsyncClient(
        base_url="https://api.music.apple.com", transport=httpx2.MockTransport(answer)
    )
    return connector


SERVICE_PLAYLISTS: Final[Mapping[str, Callable[[RemotePlaylists], object]]] = {
    "apple": _apple,
    "spotify": _spotify,
}


class FakePlaylistService:
    """A connector that reads, fills and edits the playlists of a ``RemotePlaylists``.

    A song goes by its id everywhere. ``isrcs`` says which ISRC an id has, and
    ``dates`` when it was added. Without a date the service gives none.
    """

    def __init__(self, remote: RemotePlaylists, name: str = "newfm") -> None:
        self.remote = remote
        self.name = name
        self.isrcs: dict[str, str] = {}
        self.dates: dict[str, str] = {}
        # What was asked of the service, in order.
        self.asked: list[str] = []
        # What the next write raises.
        self.error: Exception | None = None
        self.batch_size = 100
        # The songs that it gives no answer about.
        self.silent_about: frozenset[str] = frozenset()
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
            can_add=playlist_id not in self.remote.closed,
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
        return ConnectorPlaylistItem(
            song_id, position, added_at=self.dates.get(song_id), extras=extras
        )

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

    async def has_songs(self, song_ids: Sequence[str]) -> dict[str, bool]:
        return {
            song_id: song_id not in self.remote.gone
            for song_id in song_ids
            if song_id not in self.silent_about
        }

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

    async def create_playlist(
        self, name: str, description: str, *, public: bool = False
    ) -> ConnectorPlaylist:
        if self._write("create"):
            raise PlaylistMayExistError("New FM")
        return self._playlist(self.remote.create(name), tracks_known=False)

    async def add_songs(
        self,
        playlist_id: str,
        song_ids: Sequence[str],
        report: SentReport = nobody_asked,
    ) -> SongsAdded:
        for added in range(0, len(song_ids), self.batch_size):
            batch = song_ids[added : added + self.batch_size]
            report(Sent(added, len(batch)))
            try:
                error = self._write("add")
            except ConnectorActionRequiredError:
                report(Sent(added))
                raise
            in_doubt = len(self.remote.writes) in self.remote.unanswered
            if error is None or in_doubt:
                self.remote.songs[playlist_id].extend(batch)
            if error is not None:
                left = len(batch) if in_doubt else 0
                report(Sent(added, left))
                return SongsAdded(added, left, error)
            report(Sent(added + len(batch)))
        return SongsAdded(len(song_ids))

    async def edit_playlist(
        self,
        playlist_id: str,
        edits: Sequence[PlaylistEdit],
        report: SentReport = nobody_asked,
    ) -> PlaylistOpsOutcome:
        songs = self.remote.songs[playlist_id]
        for applied, edit in enumerate(edits):
            report(Sent(applied))
            if error := self._write(edit.type.value):
                return PlaylistOpsOutcome(applied, error=error)
            if edit.type is not PlaylistEditType.ADD:
                at = edit.position if edit.from_position is None else edit.from_position
                assert songs.pop(at) == edit.song_id
            if edit.type is not PlaylistEditType.REMOVE:
                songs.insert(edit.position, edit.song_id)
        report(Sent(len(edits)))
        return PlaylistOpsOutcome(len(edits), snapshot_id="after")

    async def update_playlist_metadata(
        self, playlist_id: str, metadata_updates: dict[str, str]
    ) -> None:
        if error := self._write("rename"):
            raise ConnectorSyncError(self.name, error)
        self.remote.names[playlist_id] = metadata_updates["name"]


@define
class SongSearch:
    """What a service answers when mixd looks for songs there, by their titles."""

    # The songs that it has, each with its id there.
    has: dict[str, str] = field(factory=dict)
    # The songs whose search always fails.
    silent: frozenset[str] = frozenset()
    # It answers no search at all.
    down: bool = False
    # The titles of each request, in order.
    asked: list[list[str]] = field(factory=list)

    def answer_for(self, uow: MagicMock) -> None:
        """Let the lookups of this unit of work ask here."""
        identities = AsyncMock()
        identities.get_existing_identity_mappings.return_value = {}
        identities.get_raw_external_matches.side_effect = self._answer
        identities.persist_identity_mappings.side_effect = self._store
        uow.get_track_identity_service = MagicMock(return_value=identities)

    async def _answer(
        self, songs: Sequence[Track], connector: str, *_: object, **__: object
    ) -> ProviderMatchResult:
        self.asked.append([song.title for song in songs])

        def failure(song: Track) -> MatchFailure:
            silent = self.down or song.title in self.silent
            reason = (
                MatchFailureReason.API_ERROR
                if silent
                else MatchFailureReason.NO_RESULTS
            )
            return MatchFailure(song.id, reason, connector, "isrc", "timed out")

        found = [] if self.down else [s for s in songs if s.title in self.has]
        return ProviderMatchResult(
            {
                song.id: {
                    "connector_id": self.has[song.title],
                    "match_method": "isrc",
                    "service_data": {
                        "title": song.title,
                        "artist": song.artists_display,
                        "artists": [a.credited_name for a in song.artists],
                        "duration_ms": song.duration_ms,
                        "isrc": song.isrc,
                    },
                }
                for song in found
            },
            [failure(song) for song in songs if song not in found],
        )

    @staticmethod
    async def _store(
        matches: Mapping[UUID, MatchResult], connector: str
    ) -> dict[UUID, MatchResult]:
        return {
            song_id: evolve(
                match,
                track=evolve(
                    match.track,
                    connector_track_identifiers={
                        **match.track.connector_track_identifiers,
                        connector: match.connector_id,
                    },
                ),
            )
            for song_id, match in matches.items()
        }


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
