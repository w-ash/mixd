"""Album repository protocols: canonical albums and their connector records.

The canonical row, its credits and its tracks are one protocol. The
connector-side record and its mappings are the generic connector-record seam.
"""

from collections.abc import Awaitable, Mapping, Sequence
from datetime import datetime
from typing import Final, Literal, Protocol, TypedDict
from uuid import UUID

from attrs import define

from src.domain.entities.album import Album, AlbumType, ConnectorAlbum
from src.domain.entities.shared import SortKey
from src.domain.entities.track import Track
from src.domain.repositories.connector_record import (
    ConnectorRecordRepositoryProtocol,
)
from src.domain.repositories.keyset import KeysetSort, sorts
from src.domain.repositories.track import DEFAULT_LIBRARY_SCOPE, LibraryScope

type AlbumSortBy = Literal[
    "play_count_desc",
    "play_count_asc",
    "title_asc",
    "title_desc",
    "release_date_desc",
    "track_count_desc",
    "track_count_asc",
]

DEFAULT_ALBUM_SORT: Final[AlbumSortBy] = "play_count_desc"

# The one album sort registry: the repository orders and seeks by it, the
# cursor codec encodes by it. ``sorts`` stamps each entry's wire key.
ALBUM_SORTS: Final[Mapping[AlbumSortBy, KeysetSort]] = sorts(
    {
        # A total is never NULL.
        "play_count_desc": KeysetSort("play_count", "desc", computed=True),
        "play_count_asc": KeysetSort("play_count", "asc", computed=True),
        "title_asc": KeysetSort("title", "asc"),
        "title_desc": KeysetSort("title", "desc"),
        # The stored date, or the one that an edition states.
        "release_date_desc": KeysetSort(
            "shown_date", "desc", nullable=True, is_datetime=True, computed=True
        ),
        "track_count_desc": KeysetSort("track_count", "desc", computed=True),
        "track_count_asc": KeysetSort("track_count", "asc", computed=True),
    },
    # Tracks sort by title too, and artists by both totals.
    scope="album_",
)


class AlbumListingPage(TypedDict):
    """Result shape for paginated album listing queries.

    The side maps are batched over the page's ids, never one query per row.
    """

    albums: list[Album]
    total: int | None  # None when the count was skipped (cursor pages)
    track_counts: dict[UUID, int]
    play_counts: dict[UUID, int]
    connector_names: dict[UUID, list[str]]
    # Thumbnails. An album whose services state no cover has no key.
    cover_urls: dict[UUID, str]
    # The last row's (sort value, id); None on the last page.
    next_page_key: tuple[object, UUID] | None


@define(frozen=True, slots=True)
class AlbumTrack:
    """One track of an album, at its position there.

    Both numbers are None for a track whose services state no position.
    """

    track: Track
    disc_number: int | None
    track_number: int | None


@define(frozen=True, slots=True)
class AlbumEdition:
    """A service album that a canonical album is on.

    ``is_mapped`` is False for one that only its tracks are on, such as a best-of
    that a service has one of its songs on. It says nothing of what the album is.
    """

    record: ConnectorAlbum
    is_mapped: bool
    is_primary: bool


@define(frozen=True, slots=True)
class AlbumIdentity:
    """What MusicBrainz says one canonical album is."""

    album_id: UUID
    release_group_mbid: str
    album_type: AlbumType | None
    secondary_types: frozenset[str]
    release_date: datetime | None


class AlbumRepositoryProtocol(Protocol):
    """Repository interface for canonical album persistence.

    On every read for display, a credit with no stored ``artist_id`` takes the
    one its evidence agrees on: the credit of the same name on the album's
    tracks, or on a mapped service edition. Evidence that names two artists
    names neither. A name that the album credits twice has no evidence.

    A type or a date that MusicBrainz does not state is the one that a service
    edition mapped to the album states, a primary one first. ``get_owned`` gives the
    album as it is stored.
    """

    def get_album_by_id(
        self, album_id: UUID, *, user_id: str
    ) -> Awaitable[Album | None]:
        """Get one album, scoped to the user. None when absent or another tenant's."""
        ...

    def get_owned(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[list[Album]]:
        """The user's albums of a batch, with their credits as stored."""
        ...

    def get_album_tracks(
        self,
        album_id: UUID,
        *,
        user_id: str,
        library: LibraryScope = DEFAULT_LIBRARY_SCOPE,
    ) -> Awaitable[list[AlbumTrack]]:
        """The album's tracks in disc and track order, each one time.

        A track's position is its place on one edition: of the primary
        editions, the one that places the most of these tracks. A track not on
        it takes the position its own primary mapping states. A track with no
        position comes last, by title. ``library`` keeps the library's tracks,
        the ones outside it, or both. Empty when the album is absent or
        another tenant's.
        """
        ...

    def get_cover_urls(
        self, album_ids: Sequence[UUID], *, user_id: str, min_width: int | None = None
    ) -> Awaitable[dict[UUID, str]]:
        """The cover art of a batch, from the services' own records.

        The largest image, or with ``min_width`` the smallest one at least that
        many pixels wide. A primary edition's cover wins. An album with no cover
        has no key.
        """
        ...

    def count_tracks_by_album(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, int]]:
        """Count every track of each album, also the ones outside the library.

        An album without any track is one that nothing needs.
        """
        ...

    def list_albums(
        self,
        *,
        user_id: str,
        query: str | None = None,
        artist_id: UUID | None = None,
        sort_by: AlbumSortBy = DEFAULT_ALBUM_SORT,
        limit: int = 50,
        offset: int = 0,
        after_value: SortKey | None = None,
        after_id: UUID | None = None,
        include_total: bool = True,
    ) -> Awaitable[AlbumListingPage]:
        """List the library's albums: the ones that a library track is on.

        Keyset paging engages when ``after_id`` is given and falls back to
        OFFSET otherwise. ``query`` is a substring match on the title and on
        each credited artist name. ``artist_id`` keeps the albums credited to
        that artist.
        """
        ...

    def find_editions(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, list[AlbumEdition]]]:
        """The service albums that each album is mapped to or its tracks are on.

        The one that holds the most of the album's tracks comes first. Each
        record carries the service's own album credits.
        """
        ...

    def list_due_ids(
        self, *, user_id: str, limit: int | None = None
    ) -> Awaitable[list[UUID]]:
        """The library albums that the services are to be asked about.

        :func:`~src.domain.matching.batch_answers.is_due` is the rule. The
        unidentified come first, and of those the ones nobody asked about.
        """
        ...

    def save_albums(self, albums: Sequence[Album]) -> Awaitable[None]:
        """Insert a batch of new canonical albums and their credits.

        One statement per table. The domain mints ``Album.id``, so the caller
        already holds what this writes.
        """
        ...

    def discard(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[None]:
        """Delete a batch of canonical albums. Their credits and mappings go too.

        An album that a track is on is not deleted: the statement fails.
        """
        ...

    def set_identity(
        self, identities: Sequence[AlbumIdentity], *, user_id: str
    ) -> Awaitable[None]:
        """Write the release group and what it states, touching ``updated_at``.

        The statement replaces the stored type and secondary types. One
        without a date keeps the stored date.
        """
        ...

    def link_credit_artists(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[int]:
        """Store the artist that each unlinked credit's evidence agrees on.

        Returns how many credits were linked. A linked credit is left alone.
        """
        ...

    def set_credits(self, albums: Sequence[Album], *, user_id: str) -> Awaitable[None]:
        """Replace the credits and ``is_various`` of a batch with the ones it has.

        A credit whose name does not change keeps its artist.
        """
        ...

    def set_track_albums(
        self, placements: Mapping[UUID, UUID], *, user_id: str
    ) -> Awaitable[int]:
        """Put each track (key) on its album (value), and return how many moved.

        Only a track with no album is placed.
        """
        ...

    def touch(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[int]:
        """Move ``updated_at`` on a batch without changing anything else.

        Returns how many of the batch are there. They stay locked.
        """
        ...

    def lock(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[set[UUID]]:
        """Lock a batch until the transaction ends, in the order every batch uses.

        Returns the ids that are there.
        """
        ...

    def mark_enriched(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[None]:
        """Stamp ``enriched_at``: the services answered, whatever they found."""
        ...

    def mark_due(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[None]:
        """Take the stamp off a batch, so that the next lookup asks about it."""
        ...


type AlbumConnectorRepositoryProtocol = ConnectorRecordRepositoryProtocol[
    ConnectorAlbum, Album
]

__all__ = [
    "ALBUM_SORTS",
    "DEFAULT_ALBUM_SORT",
    "AlbumConnectorRepositoryProtocol",
    "AlbumEdition",
    "AlbumIdentity",
    "AlbumListingPage",
    "AlbumRepositoryProtocol",
    "AlbumSortBy",
    "AlbumTrack",
]
