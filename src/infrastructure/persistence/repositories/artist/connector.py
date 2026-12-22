"""The artist instantiations of the connector-record and mapping repositories.

The mapping mechanism — assert, live scoping, election, event recording — is
the generic :class:`MappingRepository`; :class:`ArtistMappingRepository` is its
artist instantiation and adds nothing, because artists keep no state outside
the mapping table that a Core write could leave stale. (``DBArtist.mappings``
is ``lazy="raise_on_sql"`` and nothing in this stack eager-loads it, so the
``_expire_owner_identity`` hook has nothing to expire.)

``artist_mappings`` is a ``claim="hold"`` table: two canonical artists may meet
on one service id, and the first to map it keeps it.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities.artist import Artist, ArtistMapping, ConnectorArtist
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistMapping,
    DBConnectorArtist,
)
from src.infrastructure.persistence.repositories._shared.connector_records import (
    ConnectorRecordRepository,
    ConnectorRecordShape,
)
from src.infrastructure.persistence.repositories._shared.mapping import (
    MappingRepository,
    MappingShape,
)
from src.infrastructure.persistence.repositories.artist.mapper import (
    ArtistMapper,
    ArtistMappingMapper,
    ConnectorArtistMapper,
)

# The live-identity key — the columns behind ``uq_artist_mappings_user_connector``.
# Plain unique, not partial: with no supersession every row is live.
ARTIST_MAPPING_SHAPE = MappingShape(
    entity_kind="artist",
    owner_id_col="artist_id",
    connector_id_col="connector_artist_id",
    live_key=("user_id", "connector_artist_id"),
    supersession=False,
    claim="hold",
)


class ArtistMappingRepository(MappingRepository[DBArtistMapping, ArtistMapping]):
    """The artist instantiation of the generic mapping mechanism."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with database session and data mapper."""
        super().__init__(
            session=session,
            model_class=DBArtistMapping,
            mapper=ArtistMappingMapper(),
            shape=ARTIST_MAPPING_SHAPE,
        )


# The unique key behind ``uq_connector_artists_identity``. No augmentable
# columns: what a service did not state about its artist stays unstated.
CONNECTOR_ARTIST_SHAPE = ConnectorRecordShape(
    identifier_col="connector_artist_identifier"
)


class ArtistConnectorRepository(
    ConnectorRecordRepository[DBConnectorArtist, ConnectorArtist, DBArtist, Artist]
):
    """The artist instantiation of the generic connector-record repository."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with database session and data mappers."""
        super().__init__(
            session,
            model_class=DBConnectorArtist,
            mapper=ConnectorArtistMapper(),
            shape=CONNECTOR_ARTIST_SHAPE,
            mappings=ArtistMappingRepository(session),
            owner_model=DBArtist,
            owner_mapper=ArtistMapper(),
        )


__all__ = [
    "ARTIST_MAPPING_SHAPE",
    "ArtistConnectorRepository",
    "ArtistMappingRepository",
]
