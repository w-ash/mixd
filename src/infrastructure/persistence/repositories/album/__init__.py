"""Album repositories package.

The canonical repository, and the connector-side instantiations of the generic
record and mapping repositories.
"""

from src.infrastructure.persistence.repositories.album.connector import (
    ALBUM_MAPPING_SHAPE,
    AlbumConnectorRepository,
    AlbumMappingRepository,
)
from src.infrastructure.persistence.repositories.album.core import AlbumRepository

__all__ = [
    "ALBUM_MAPPING_SHAPE",
    "AlbumConnectorRepository",
    "AlbumMappingRepository",
    "AlbumRepository",
]
