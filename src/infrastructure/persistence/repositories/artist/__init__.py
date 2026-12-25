"""Artist repositories package.

Mirrors ``repositories/track/``: the canonical repository, the connector-side
instantiations of the generic record and mapping repositories, the favorites
presence store, the groups, and the alias cache.
"""

from src.infrastructure.persistence.repositories.artist.aliases import (
    ArtistAliasRepository,
)
from src.infrastructure.persistence.repositories.artist.connector import (
    ARTIST_MAPPING_SHAPE,
    ArtistConnectorRepository,
    ArtistMappingRepository,
)
from src.infrastructure.persistence.repositories.artist.core import ArtistRepository
from src.infrastructure.persistence.repositories.artist.favorites import (
    ArtistFavoriteRepository,
)
from src.infrastructure.persistence.repositories.artist.groups import (
    ArtistGroupRepository,
)

__all__ = [
    "ARTIST_MAPPING_SHAPE",
    "ArtistAliasRepository",
    "ArtistConnectorRepository",
    "ArtistFavoriteRepository",
    "ArtistGroupRepository",
    "ArtistMappingRepository",
    "ArtistRepository",
]
