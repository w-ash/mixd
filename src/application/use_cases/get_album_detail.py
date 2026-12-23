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
    # Liked on any service.
    liked_track_ids: set[UUID]
    annotations: TrackAnnotations
    cover_url: str | None
    connector_mappings: list[AlbumConnectorMappingInfo]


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

        Raises:
            NotFoundError: The album does not exist, or belongs to another user.
        """
        album_id, user_id = command.album_id, command.user_id
        async with uow:
            albums = uow.get_album_repository()
            album = await albums.get_album_by_id(album_id, user_id=user_id)
            if album is None:
                raise NotFoundError(f"Album {album_id} not found")

            tracks = await albums.get_album_tracks(album_id, user_id=user_id)
            track_ids = [entry.track.id for entry in tracks]
            likes = await uow.get_like_repository().get_liked_status_batch(
                track_ids, user_id=user_id
            )
            annotations = await read_track_annotations(track_ids, uow, user_id=user_id)
            covers = await albums.get_cover_urls([album_id], user_id=user_id)
            connectors = uow.get_album_connector_repository()
            mappings = await connectors.get_full_mappings_for_owner(
                album_id, user_id=user_id
            )

            return GetAlbumDetailResult(
                album=album,
                tracks=tracks,
                liked_track_ids=set(likes),
                annotations=annotations,
                cover_url=covers.get(album_id),
                connector_mappings=[
                    _to_mapping_info(mapping, self.catalog) for mapping in mappings
                ],
            )


async def run_get_album_detail(*, user_id: str, album_id: UUID) -> GetAlbumDetailResult:
    """Read one album's detail view via ``execute_use_case`` — the CLI's entry."""
    from src.application.runner import execute_use_case

    command = GetAlbumDetailCommand(user_id=user_id, album_id=album_id)
    return await execute_use_case(
        lambda uow: GetAlbumDetailUseCase().execute(command, uow), user_id=user_id
    )
