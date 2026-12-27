"""Album mappers: pure functions of the loaded row, no session, no writes."""

from collections.abc import Iterable, Sequence
from typing import cast, override

from attrs import define
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.interfaces import ORMOption

from src.domain.entities import ensure_utc
from src.domain.entities.album import (
    Album,
    AlbumMapping,
    ConnectorAlbum,
    is_album_type,
)
from src.domain.entities.album_facts import AlbumCover
from src.domain.entities.shared import (
    JsonDict,
    json_int,
    json_str,
)
from src.domain.matching.album_enrichment import ALBUM_LOOKUP_VERSION
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumArtist,
    DBAlbumMapping,
    DBConnectorAlbum,
)
from src.infrastructure.persistence.repositories._shared.credits import (
    read_canonical_credits,
)
from src.infrastructure.persistence.repositories.mappers import (
    BaseModelMapper,
    mapping_vocabulary,
)


def read_covers(stored: list[JsonDict] | None) -> tuple[AlbumCover, ...]:
    """The covers of a ``connector_albums`` row."""
    return tuple(
        AlbumCover(json_str(cover["url"]), json_int(cover.get("width")) or None)
        for cover in stored or ()
    )


def cover_url(
    covers: Iterable[AlbumCover], *, min_width: int | None = None
) -> str | None:
    """The address of one of the covers, or None when there are none.

    The largest one, or with ``min_width`` the smallest one at least that wide.
    When none is that wide, the largest again. A cover with no stated width ranks
    last.
    """
    largest_first = sorted(covers, key=lambda cover: cover.width or 0, reverse=True)
    if not largest_first:
        return None
    if min_width is not None:
        wide_enough = [c for c in largest_first if (c.width or 0) >= min_width]
        if wide_enough:
            return wide_enough[-1].url
    return largest_first[0].url


@define(frozen=True, slots=True)
class AlbumMapper(BaseModelMapper[DBAlbum, Album]):
    """Bidirectional mapper for the canonical album row."""

    @override
    @staticmethod
    async def to_domain(db_model: DBAlbum) -> Album:
        """Convert a database album to the domain entity.

        ``album_type`` is narrowed at the boundary: a value the domain
        vocabulary no longer knows reads as ``None``, and so does ``enriched_at``
        when a lookup of another version set it.
        """
        album_type = db_model.album_type
        return Album(
            title=db_model.title,
            user_id=db_model.user_id,
            artists=read_canonical_credits(
                db_model.loaded_list(DBAlbum.artist_credits, DBAlbumArtist)
            ),
            is_various=db_model.is_various,
            release_date=ensure_utc(db_model.release_date),
            album_type=(
                album_type
                if album_type is not None and is_album_type(album_type)
                else None
            ),
            secondary_types=db_model.secondary_types,
            release_group_mbid=db_model.release_group_mbid,
            enriched_at=(
                ensure_utc(db_model.enriched_at)
                if db_model.lookup_version == ALBUM_LOOKUP_VERSION
                else None
            ),
            id=db_model.id,
        )

    @override
    @staticmethod
    def to_db(domain_model: Album) -> DBAlbum:
        """Convert a domain album to the database model, credits aside."""
        return DBAlbum(
            id=domain_model.id,
            user_id=domain_model.user_id,
            title=domain_model.title,
            is_various=domain_model.is_various,
            album_type=domain_model.album_type,
            secondary_types=sorted(domain_model.secondary_types),
            release_date=domain_model.release_date,
            release_group_mbid=domain_model.release_group_mbid,
        )

    @override
    @staticmethod
    def get_default_relationships() -> Sequence[ORMOption]:
        """The credit rows: an album without them is not a valid entity."""
        return [selectinload(DBAlbum.artist_credits)]


@define(frozen=True, slots=True)
class ConnectorAlbumMapper(BaseModelMapper[DBConnectorAlbum, ConnectorAlbum]):
    """Bidirectional mapper for the global connector-album cache row.

    ``artists`` stays empty on a read: the credits are rows of
    ``connector_album_artists``, and no reader needs them through this mapper.
    """

    @override
    @staticmethod
    async def to_domain(db_model: DBConnectorAlbum) -> ConnectorAlbum:
        """Convert a database connector album to the domain entity."""
        return ConnectorAlbum(
            connector_name=db_model.connector_name,
            connector_album_identifier=db_model.connector_album_identifier,
            title=db_model.title,
            artists=(),
            family_identifier=db_model.family_identifier,
            barcode=db_model.barcode,
            format=db_model.format,
            release_date=db_model.release_date,
            covers=read_covers(db_model.covers),
            raw_metadata=db_model.raw_metadata,
            last_updated=ensure_utc(db_model.last_updated),
            id=db_model.id,
        )

    @override
    @staticmethod
    def to_db(domain_model: ConnectorAlbum) -> DBConnectorAlbum:
        """Convert a domain connector album to the database model, credits aside."""
        return DBConnectorAlbum(
            id=domain_model.id,
            connector_name=domain_model.connector_name,
            connector_album_identifier=domain_model.connector_album_identifier,
            title=domain_model.title,
            family_identifier=domain_model.family_identifier,
            barcode=domain_model.barcode,
            format=domain_model.format,
            release_date=domain_model.release_date,
            covers=[
                {"url": cover.url, "width": cover.width}
                for cover in domain_model.covers
            ]
            or None,
            raw_metadata=domain_model.raw_metadata,
            last_updated=domain_model.last_updated,
        )


@define(frozen=True, slots=True)
class AlbumMappingMapper(BaseModelMapper[DBAlbumMapping, AlbumMapping]):
    """Bidirectional mapper for one album mapping."""

    @override
    @staticmethod
    async def to_domain(db_model: DBAlbumMapping) -> AlbumMapping:
        """Convert a database album mapping to the domain entity."""
        method, origin = mapping_vocabulary(db_model)
        return AlbumMapping(
            user_id=db_model.user_id,
            album_id=db_model.album_id,
            connector_album_id=db_model.connector_album_id,
            connector_name=db_model.connector_name,
            match_method=method,
            confidence=db_model.confidence,
            confidence_evidence=cast(
                "dict[str, object] | None", db_model.confidence_evidence
            ),
            origin=origin,
            is_primary=db_model.is_primary,
            last_seen_at=ensure_utc(db_model.last_seen_at),
            created_at=ensure_utc(db_model.created_at),
            updated_at=ensure_utc(db_model.updated_at),
            id=db_model.id,
        )

    @override
    @staticmethod
    def to_db(domain_model: AlbumMapping) -> DBAlbumMapping:
        """Convert a domain album mapping to the database model."""
        return DBAlbumMapping(
            id=domain_model.id,
            user_id=domain_model.user_id,
            album_id=domain_model.album_id,
            connector_album_id=domain_model.connector_album_id,
            connector_name=domain_model.connector_name,
            match_method=domain_model.match_method,
            confidence=domain_model.confidence,
            confidence_evidence=domain_model.confidence_evidence,
            origin=domain_model.origin,
            is_primary=domain_model.is_primary,
            last_seen_at=domain_model.last_seen_at,
        )
