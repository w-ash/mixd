"""What the album enrichment run reads from the services, and the ports for it.

MusicBrainz states which release group an album is. A streaming service's own
album object states what its track payloads leave out: the barcode, the cover,
and where each track sits.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from attrs import define, field

from src.domain.entities.album import AlbumType, ConnectorAlbum


@define(frozen=True, slots=True)
class ReleaseGroup:
    """One MusicBrainz release group: the work that its releases are editions of.

    ``primary_credit`` is the first credited name, as the release group spells
    it. ``edition_titles`` are the titles of the releases that led to the
    group, because an edition can have a title of its own ("OK Computer
    OKNOTOK 1997 2017" is a release of "OK Computer"). Only a lookup states
    ``urls``, the group's pages on other services; None when none did.
    """

    mbid: str
    title: str
    primary_credit: str | None
    album_type: AlbumType | None
    secondary_types: frozenset[str]
    first_release_date: datetime | None
    edition_titles: tuple[str, ...] = ()
    urls: tuple[str, ...] | None = None


@define(frozen=True, slots=True)
class Release:
    """One MusicBrainz release, and the group it is an edition of."""

    mbid: str
    title: str
    barcode: str | None
    group: ReleaseGroup


class AlbumEnrichmentProviderProtocol(Protocol):
    """Port for the source of album identity.

    Each call raises :class:`~src.domain.exceptions.ServiceUnavailableError` on
    an outage, which is never "no such album".
    """

    async def search_release_groups(
        self, title: str, artist: str
    ) -> list[ReleaseGroup]:
        """Candidate release groups, best first. Empty when none match."""
        ...

    async def lookup_release_group(self, mbid: str) -> ReleaseGroup | None:
        """The full statement about one release group, or None."""
        ...

    async def lookup_release(self, mbid: str) -> Release | None:
        """One release with its group, or None when it does not resolve."""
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


@define(frozen=True, slots=True)
class AlbumPayloads:
    """The answer to a batch read, by album identifier.

    An ``unanswered`` id got no answer. An id in neither field is dead.
    """

    found: Mapping[str, AlbumPayload] = field(factory=dict[str, AlbumPayload])
    unanswered: frozenset[str] = frozenset()
