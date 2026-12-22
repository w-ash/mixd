"""The album instantiations of the connector-record and mapping repositories.

``album_mappings`` is a ``claim="hold"`` table: two canonical albums may meet on
one service id, and the first to map it keeps it.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities.album import Album, AlbumMapping, ConnectorAlbum
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumMapping,
    DBConnectorAlbum,
)
from src.infrastructure.persistence.repositories._shared.connector_records import (
    ConnectorRecordRepository,
    ConnectorRecordShape,
)
from src.infrastructure.persistence.repositories._shared.mapping import (
    MappingRepository,
    MappingShape,
)
from src.infrastructure.persistence.repositories.album.mapper import (
    AlbumMapper,
    AlbumMappingMapper,
    ConnectorAlbumMapper,
)

# The live-identity key — the columns behind ``uq_album_mappings_user_connector``.
ALBUM_MAPPING_SHAPE = MappingShape(
    entity_kind="album",
    owner_id_col="album_id",
    connector_id_col="connector_album_id",
    live_key=("user_id", "connector_album_id"),
    supersession=False,
    claim="hold",
)

# The unique key behind ``uq_connector_albums_identity``. A track payload states
# neither augmentable column; enrichment fills them. A cached playlist dump can
# lack the cover art a fresh payload states, so payloads merge.
CONNECTOR_ALBUM_SHAPE = ConnectorRecordShape(
    identifier_col="connector_album_identifier",
    augment_cols=("barcode", "family_identifier"),
    merge_cols=("raw_metadata",),
)


class AlbumMappingRepository(MappingRepository[DBAlbumMapping, AlbumMapping]):
    """The album instantiation of the generic mapping mechanism."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with database session and data mapper."""
        super().__init__(
            session=session,
            model_class=DBAlbumMapping,
            mapper=AlbumMappingMapper(),
            shape=ALBUM_MAPPING_SHAPE,
        )


class AlbumConnectorRepository(
    ConnectorRecordRepository[DBConnectorAlbum, ConnectorAlbum, DBAlbum, Album]
):
    """The album instantiation of the generic connector-record repository."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with database session and data mappers."""
        super().__init__(
            session,
            model_class=DBConnectorAlbum,
            mapper=ConnectorAlbumMapper(),
            shape=CONNECTOR_ALBUM_SHAPE,
            mappings=AlbumMappingRepository(session),
            owner_model=DBAlbum,
            owner_mapper=AlbumMapper(),
        )
