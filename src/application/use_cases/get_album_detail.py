"""Use case for the album detail view.

Assembles what ``/albums/{id}`` renders in one transaction: the canonical album
with its credits, its tracks in disc and track order with what the user wrote
on them, its cover, and the service editions mapped to it.
"""

from uuid import UUID

from attrs import define, field

from src.application.use_cases._shared.connector_catalog import (
    ConnectorCatalog,
    default_connector_catalog,
)
from src.application.use_cases._shared.track_annotations import (
    TrackAnnotations,
    read_track_annotations,
)
from src.domain.entities.album import Album, ConnectorAlbum
from src.domain.exceptions import NotFoundError
from src.domain.repositories.album import AlbumTrack
from src.domain.repositories.connector_record import MappedRecord
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class AlbumConnectorMappingInfo:
    """One service edition mapped to an album.

    ``title`` is the service's own title for the edition ("Nevermind
    (Remastered)"), which the canonical album does not keep.
    """

    connector_name: str
    connector_album_identifier: str
    title: str
    is_primary: bool
    match_method: str
    confidence: int
    external_url: str | None


@define(frozen=True, slots=True)
class GetAlbumDetailCommand:
    """Identify the album to assemble."""

    user_id: str
    album_id: UUID


@define(frozen=True, slots=True)
class GetAlbumDetailResult:
    """Everything the album detail page renders."""

    album: Album
    tracks: list[AlbumTrack]
    # The tracks that are not in the library: none of them, or all.
    outside_library_ids: set[UUID]
    # Liked on any service.
    liked_track_ids: set[UUID]
    annotations: TrackAnnotations
    cover_url: str | None
    connector_mappings: list[AlbumConnectorMappingInfo]

    @property
    def track_count(self) -> int:
        """How many of the tracks are in the library."""
        return len(self.tracks) - len(self.outside_library_ids)

    @property
    def play_count(self) -> int:
        """The plays of all the tracks."""
        return sum(entry.track.play_count for entry in self.tracks)


def _to_mapping_info(
    mapping: MappedRecord[ConnectorAlbum], catalog: ConnectorCatalog
) -> AlbumConnectorMappingInfo:
    record = mapping.record
    return AlbumConnectorMappingInfo(
        connector_name=record.connector_name,
        connector_album_identifier=record.connector_album_identifier,
        title=record.title,
        is_primary=mapping.is_primary,
        match_method=mapping.match_method,
        confidence=mapping.confidence,
        external_url=catalog.album_url(record),
    )


async def _find_album(
    album_id: UUID, uow: UnitOfWorkProtocol, *, user_id: str
) -> Album:
    """The album at an id, or the one that it became part of."""
    albums = uow.get_album_repository()
    events = uow.get_resolution_event_repository()
    current: UUID | None = album_id
    seen: set[UUID] = set()
    while current is not None and current not in seen:
        album = await albums.get_album_by_id(current, user_id=user_id)
        if album is not None:
            return album
        seen.add(current)
        current = await events.find_successor(
            current, entity_kind="album", user_id=user_id
        )
    raise NotFoundError(f"Album {album_id} not found")


@define(slots=True)
class GetAlbumDetailUseCase:
    """Assemble one album's detail view.

    ``catalog`` answers each edition's "open on <service>" link from the
    connector registry's ``album_url`` hooks.
    """

    catalog: ConnectorCatalog = field(factory=default_connector_catalog)

    async def execute(
        self, command: GetAlbumDetailCommand, uow: UnitOfWorkProtocol
    ) -> GetAlbumDetailResult:
        """Read the album and everything the detail page hangs off it.

        An album that became part of another answers with that one, so an old
        link still opens a page. An album with no library track gives the tracks
        that are outside it.

        Raises:
            NotFoundError: The album does not exist, or belongs to another user.
        """
        user_id = command.user_id
        async with uow:
            albums = uow.get_album_repository()
            album = await _find_album(command.album_id, uow, user_id=user_id)
            album_id = album.id
            tracks = await albums.get_album_tracks(album_id, user_id=user_id)
            outside_library = not tracks
            if outside_library:
                tracks = await albums.get_album_tracks(
                    album_id, user_id=user_id, library="out"
                )
            track_ids = [entry.track.id for entry in tracks]
            likes = await uow.get_like_repository().get_liked_status_batch(
                track_ids, user_id=user_id
            )
            annotations = await read_track_annotations(track_ids, uow, user_id=user_id)
            covers = await albums.get_cover_urls([album_id], user_id=user_id)
            connectors = uow.get_album_connector_repository()
            mappings = await connectors.get_full_mappings([album_id], user_id=user_id)

            return GetAlbumDetailResult(
                album=album,
                tracks=tracks,
                outside_library_ids=set(track_ids) if outside_library else set(),
                liked_track_ids=set(likes),
                annotations=annotations,
                cover_url=covers.get(album_id),
                connector_mappings=[
                    _to_mapping_info(mapping, self.catalog)
                    for mapping in mappings.get(album_id, ())
                ],
            )


async def run_get_album_detail(*, user_id: str, album_id: UUID) -> GetAlbumDetailResult:
    """Read one album's detail view via ``execute_use_case`` — the CLI's entry."""
    from src.application.runner import execute_use_case

    command = GetAlbumDetailCommand(user_id=user_id, album_id=album_id)
    return await execute_use_case(
        lambda uow: GetAlbumDetailUseCase().execute(command, uow), user_id=user_id
    )
