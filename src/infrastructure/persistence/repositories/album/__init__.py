"""Album repositories package: the connector-side instantiations."""

from src.infrastructure.persistence.repositories.album.connector import (
    ALBUM_MAPPING_SHAPE,
    AlbumConnectorRepository,
    AlbumMappingRepository,
)

__all__ = [
    "ALBUM_MAPPING_SHAPE",
    "AlbumConnectorRepository",
    "AlbumMappingRepository",
]
