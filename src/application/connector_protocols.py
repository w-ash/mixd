"""Connector capability protocols and the capability-gated resolver.

These protocols define what music service connectors can do (read liked tracks,
add likes, playlist CRUD, fetch metadata). They live at the application layer
so use cases and connector resolvers can reference them without importing from
infrastructure. ``resolve_connector_capability`` is the one gate both the use
case resolvers and workflow nodes narrow through.

Separated from ``workflows.protocols`` to break a circular import chain:
``_shared`` -> ``connector_resolver`` -> ``workflows.protocols`` -> ``workflows/__init__``
-> node factories -> use cases -> ``_shared``.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Final, Protocol, runtime_checkable
from uuid import UUID

from src.domain.entities import ConnectorPlaylist, ConnectorTrack
from src.domain.entities.connector import (
    Capability,
    ConnectorDescriptor,
    ImportMode,
)
from src.domain.entities.likes import (
    LikeResult,
    LikesPage,
    LikeToRemove,
    RemovalResult,
)
from src.domain.entities.playback import Playback, PlaybackAction
from src.domain.entities.shared import JsonValue
from src.domain.entities.track import Track
from src.domain.matching.album_enrichment import AlbumPayload
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.playlist.edits import (
    PlaylistEdit,
    PlaylistOpsOutcome,
    SentReport,
    SongsAdded,
    nobody_asked,
)


@runtime_checkable
class TrackConversionConnector(Protocol):
    """Connector that can convert raw track data dicts to ConnectorTrack entities.

    Used for the entries of a playlist that carry the service's own song object.
    """

    def convert_track_to_connector(
        self, track_data: Mapping[str, JsonValue]
    ) -> ConnectorTrack:
        """Convert raw external track data to a ConnectorTrack domain entity."""
        ...


@runtime_checkable
class Closeable(Protocol):
    """Connector that owns resources (httpx2 pools) requiring explicit cleanup."""

    async def aclose(self) -> None:
        """Release resources held by this connector instance."""
        ...


@runtime_checkable
class TrackMetadataConnector(Protocol):
    """Protocol for connectors that can fetch complete external track data.

    Provides a unified interface for all connectors to retrieve complete track
    records from external services. Defined at application/domain boundary so
    application code can reference it without importing from infrastructure.
    """

    async def get_external_track_data(
        self,
        tracks: list[Track],
        progress_callback: Callable[[int, int, str], Awaitable[None]] | None = None,
    ) -> dict[UUID, Mapping[str, JsonValue]]:
        """Retrieve complete track data from the external service for multiple tracks."""
        ...


@runtime_checkable
class LikesReader(Protocol):
    """Connector that can list the songs that the user likes on its service."""

    async def get_likes(self, cursor: str | None = None) -> LikesPage:
        """Read one page. No cursor asks for the first one.

        Raises when the page can't be read: an empty page says that the user
        likes nothing there.
        """
        ...


@runtime_checkable
class LikesWriter(Protocol):
    """Connector that can like songs on its service, and take likes back.

    Each request goes out once.
    """

    async def add_likes(self, songs: Sequence[Track]) -> list[LikeResult]:
        """Like every song, with one result for each, in the order given.

        The adapter takes what its service needs from the song: its names, or
        its id there. A song that the user dislikes there keeps that. A song that
        fails says so in its result and doesn't stop the rest. A sign-in that is
        refused does, so that error is raised.
        """
        ...

    async def remove_likes(self, likes: Sequence[LikeToRemove]) -> list[RemovalResult]:
        """Take each like back, with one result for each, in the order given.

        A song is ``removed`` when the like is gone from every id that it has there,
        and nothing but a like is touched. Failures are told as in ``add_likes``.
        """
        ...


@runtime_checkable
class LikesChecker(Protocol):
    """Connector that can say whether the user likes a song on its service."""

    async def check_likes(self, songs: Sequence[Track]) -> dict[UUID, bool]:
        """Whether each song is liked there, by the song's own id.

        A song that the service gave no answer for is left out.
        """
        ...


@runtime_checkable
class DiscogsCollectionConnector(Protocol):
    """Connector exposing a raw, read-only view of a Discogs collection.

    Raw by design (v0.11.1 Collection Snapshot): no domain entities exist for
    Discogs releases yet — matching and import are v0.13.1's job — so pages
    cross this seam as boundary-validated plain JSON mappings, the same shape
    ``TrackMetadataConnector`` uses for external track data.
    """

    async def get_stored_username(self) -> str | None:
        """Discogs username recorded at connect time; None when not connected."""
        ...

    async def fetch_username(self) -> str | None:
        """Live identity-probe username, backfilled onto the stored token.

        The fallback when the stored token lacks ``account_name``. None when
        Discogs could not be reached; raises the auth-required error when no
        usable token is stored.
        """
        ...

    async def get_collection_page_data(
        self, username: str, *, page: int = 1, per_page: int = 10
    ) -> Mapping[str, JsonValue] | None:
        """One boundary-validated collection page as plain JSON data.

        None means the fetch could not complete (suppressed transport failure).
        """
        ...

    async def save_collection_count(self, count: int) -> None:
        """Refresh the cached collection count the status probe renders."""
        ...


@runtime_checkable
class TidalFavoritesConnector(Protocol):
    """Connector exposing a raw, read-only view of Tidal favorites.

    Raw by design (v0.11.3 Favorites Snapshot, the same posture as
    ``DiscogsCollectionConnector``): no Tidal domain entities exist yet —
    matching and import are v0.13.x's job — so pages and track details cross
    this seam as boundary-validated plain JSON mappings. Tidal has no
    stored-username equivalent (the connect scope carries no identity), so
    unlike Discogs there is no username on this seam — display headers use
    the service name.
    """

    async def get_collection_items_page(
        self, cursor: str | None = None
    ) -> Mapping[str, JsonValue] | None:
        """One boundary-validated favorites page as plain JSON data.

        ``{"items": [{"id", "added_at"}], "next_cursor", "total"}`` —
        ``total`` when Tidal serves ``meta.total``, else None; ``next_cursor``
        None on the last page. None means the fetch could not complete
        (suppressed transport failure).
        """
        ...

    async def get_track_display_data(
        self, track_id: str
    ) -> Mapping[str, JsonValue] | None:
        """Display facts for one track: ``{"title", "artists": [...]}``.

        The favorites relationship carries identifiers + ``addedAt`` only,
        so rendering a row costs one of these per track. None when the track
        cannot be fetched or no longer exists.
        """
        ...

    async def save_favorites_count(self, count: int) -> None:
        """Refresh the cached favorites count the status probe renders."""
        ...


@runtime_checkable
class AlbumPayloadConnector(Protocol):
    """Connector that can read its service's full album objects."""

    async def get_album_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, AlbumPayload]:
        """Read a batch of albums. A failed request costs only its own ids."""
        ...


@runtime_checkable
class TrackPayloadConnector(Protocol):
    """Connector that can read its service's tracks by id."""

    async def get_track_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, ConnectorTrack]:
        """Read a batch of tracks. A failed request costs only its own ids.

        Each payload carries the id it was asked for by, also when the service
        now has the track under another one.
        """
        ...


PlaylistFetchProgress = Callable[[int, int], Awaitable[None]]
"""Narrow pagination-progress callback: ``(fetched_so_far, total)``.

Passed into ``PlaylistReader.get_playlist`` when the caller wants
per-page progress signals during track pagination. The connector invokes
it once per page (not per track). Designed so infrastructure takes no
dependency on the application's ``ProgressEmitter`` — the caller wraps
the emitter in a closure and passes it here.
"""


@runtime_checkable
class PlaylistReader(Protocol):
    """Connector that can list and read the user's playlists on its service."""

    async def fetch_user_playlists(self) -> list[ConnectorPlaylist]:
        """List every playlist that the account owns or follows, without songs."""
        ...

    async def get_playlist(
        self, playlist_id: str, *, on_page: PlaylistFetchProgress | None = None
    ) -> ConnectorPlaylist:
        """Read one playlist with all its songs, in order, repeats included.

        An item's ``position`` is its place at the service, so an entry that can't
        be read leaves a gap.
        """
        ...

    def parse_playlist_identifier(self, raw_input: str) -> str:
        """The service's id in what a user pasted: a link, a URI or the id.

        Raises:
            ValueError: If the input is empty or has no id in it.
        """
        ...


@runtime_checkable
class PlaylistWriter(Protocol):
    """Connector that can create a playlist and add songs at the end of one."""

    async def create_playlist(
        self, name: str, description: str, *, public: bool = False
    ) -> ConnectorPlaylist:
        """Create an empty playlist and give what the service says of it.

        It is private to the user, unless ``public`` asks otherwise. Only a connector
        with a ``public_playlist_note`` is asked that. It asks once: a request without an answer can have worked.

        Raises:
            PlaylistMayExistError: If the service gave no answer.
        """
        ...

    async def has_songs(self, song_ids: Sequence[str]) -> dict[str, bool]:
        """Whether the service would take each song, by its own id for it.

        Asked before a write, because an id can outlive its song. One that the
        service gave no answer about is left out.
        """
        ...

    async def add_songs(
        self,
        playlist_id: str,
        song_ids: Sequence[str],
        report: SentReport = nobody_asked,
    ) -> SongsAdded:
        """Add songs at the end, in the order given, by the service's own ids.

        ``report`` hears before and after each request how many songs are there. No request goes out twice, and none after one that failed. A service that
        shows new songs late says in ``error`` when it doesn't show them in time. A
        sign-in that is refused raises.
        """
        ...


@runtime_checkable
class PlaylistEditor(Protocol):
    """Connector that can change what is in a playlist, and what it is called."""

    async def edit_playlist(
        self,
        playlist_id: str,
        edits: Sequence[PlaylistEdit],
        report: SentReport = nobody_asked,
    ) -> PlaylistOpsOutcome:
        """Make the edits in the order given, until one fails.

        ``report`` hears before and after each request how many edits are made.

        The copies of a song are removed together: where one goes, the edits have a
        removal for each. An adapter can remove the song by its id.

        No request goes out twice. A sign-in that is refused raises.
        """
        ...

    async def update_playlist_metadata(
        self, playlist_id: str, metadata_updates: dict[str, str]
    ) -> None:
        """Change the ``name`` or the ``description``."""
        ...


@runtime_checkable
class PlaybackController(Protocol):
    """Connector that knows what the user plays on its service, and can steer it.

    Each call sends one request, now or never: a skip that comes late is wrong.

    Both raise ``PlaybackRefusedError`` when the service refuses,
    ``RequestTurnedAwayError`` when it takes no requests for now,
    ``RequestNotSentError`` when the request can't have reached it,
    ``ServiceUnavailableError`` when it gives no usable answer, and
    ``ConnectorActionRequiredError`` when somebody has to act first.
    """

    async def read_playback(self) -> Playback | None:
        """What plays or is paused on any of the user's devices. None: nothing."""
        ...

    async def steer_playback(
        self, action: PlaybackAction, position_ms: int | None = None
    ) -> None:
        """Send one command to the device that plays. A seek needs its position.

        No usable answer can mean that it worked.

        Raises:
            NoActiveDeviceError: No device of the user can take it.
        """
        ...


type CapabilityBacking = type[object] | ImportMode

CAPABILITY_BACKING: Final[Mapping[Capability, CapabilityBacking]] = {
    "album_lookup": AlbumPayloadConnector,
    "history_import_api": "incremental",
    "history_import_file": "file",
    "likes_check": LikesChecker,
    "likes_export": LikesWriter,
    "likes_import": LikesReader,
    "playback": PlaybackController,
    "playlist_export": PlaylistWriter,
    "playlist_import": PlaylistReader,
    "playlist_sync": PlaylistEditor,
    "song_lookup": TrackPayloadConnector,
    "track_enrichment": TrackMetadataConnector,
}
"""What a connector must have for each capability that it declares.

Either the port that it implements, or, for plays, the mode that its importer takes."""

_CAPABILITY_OF_PORT: Final[Mapping[object, Capability]] = {
    backing: capability for capability, backing in CAPABILITY_BACKING.items()
}


class ConnectorLookup(Protocol):
    """Minimal provider surface the capability gate needs.

    Positional-only parameters let both ``ServiceConnectorProvider`` (uow side)
    and ``ConnectorRegistry`` (workflow side) satisfy it structurally.
    """

    def describe(self, name: str, /) -> ConnectorDescriptor:
        """Return the static descriptor for one connector.

        Raises:
            ValueError: If the connector is not registered.
        """
        ...

    def get_connector(self, name: str, /) -> object:
        """Return the connector instance; callers narrow via capability protocols."""
        ...


def resolve_connector_capability[ConnectorT](
    provider: ConnectorLookup, name: str, port: type[ConnectorT]
) -> ConnectorT:
    """Resolve a connector that declares the capability behind ``port``.

    Two distinct failures, deliberately different exception types: a connector
    that does not declare the capability is a caller error (``ValueError``),
    while one that declares it but does not implement the port is an
    adapter bug (``TypeError``) — the registry and the class disagree.

    Args:
        provider: Registry exposing ``describe`` and ``get_connector``.
        name: Connector name (e.g., ``"spotify"``, ``"lastfm"``).
        port: The port of one capability, as ``CAPABILITY_BACKING`` lists it.

    Returns:
        The connector instance, typed as ``port``.

    Raises:
        ValueError: If the connector is unregistered or lacks the capability.
        TypeError: If the connector does not implement ``port``.
    """
    capability = _CAPABILITY_OF_PORT[port]
    descriptor = provider.describe(name)
    if capability not in descriptor.capabilities:
        raise ValueError(f"Connector '{name}' does not declare '{capability}'")
    connector = provider.get_connector(name)
    if not isinstance(connector, port):
        raise TypeError(
            f"Connector '{name}' declares '{capability}' but does not implement "
            f"{port.__name__}"
        )
    return connector
