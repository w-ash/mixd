"""What album enrichment reads from the services, and the ports for it.

A streaming service's own album object states what its track payloads leave
out: the barcode, the cover, and where each track sits. MusicBrainz states
which release group an album is, by barcode or by name.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Final, Protocol

from attrs import define

from src.domain.entities.album import AlbumType, ConnectorAlbum
from src.domain.matching.batch_answers import BatchAnswers

# What a lookup stores of an album. Another number makes every album due that an
# earlier lookup marked.
ALBUM_LOOKUP_VERSION: Final = 1


@define(frozen=True, slots=True)
class ReleaseGroup:
    """One MusicBrainz release group: the work that its releases are editions of.

    ``primary_credit`` is the first credited name, as MusicBrainz spells it.
    ``edition_titles`` are the titles of the releases that led to the
    group, because an edition can have a title of its own ("OK Computer
    OKNOTOK 1997 2017" is a release of "OK Computer").
    """

    mbid: str
    title: str
    primary_credit: str | None
    album_type: AlbumType | None
    secondary_types: frozenset[str]
    first_release_date: datetime | None
    edition_titles: tuple[str, ...] = ()


@define(frozen=True, slots=True)
class AlbumQuery:
    """The title and the primary artist that an album is searched by."""

    title: str
    artist: str


class AlbumEnrichmentProviderProtocol(Protocol):
    """Port for the source of album identity. Every question is a batch."""

    async def find_by_barcode(
        self, barcodes: Sequence[str]
    ) -> BatchAnswers[str, Sequence[ReleaseGroup]]:
        """The release group of each release that has one of the barcodes.

        A release states no first release date for its group.
        """
        ...

    async def get_release_groups(
        self, mbids: Sequence[str]
    ) -> BatchAnswers[str, ReleaseGroup]:
        """The full statement about each release group."""
        ...

    async def search_release_groups(
        self, queries: Sequence[AlbumQuery]
    ) -> BatchAnswers[AlbumQuery, Sequence[ReleaseGroup]]:
        """Candidate release groups for each query.

        A query can get the hits of others too: the caller decides which agree.
        """
        ...


@define(frozen=True, slots=True)
class TrackPosition:
    """Where a service puts one of its tracks on one of its albums."""

    connector_track_identifier: str
    disc_number: int | None
    track_number: int


@define(frozen=True, slots=True)
class AlbumPayload:
    """A service's own full statement about one of its albums."""

    record: ConnectorAlbum
    positions: tuple[TrackPosition, ...]
