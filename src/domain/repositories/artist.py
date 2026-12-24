"""Artist repository protocols: canonical artists, connector records, favorites, aliases.

One module per aggregate, like ``track.py`` and ``like.py``. Four protocols
split by what they persist — the canonical row, the connector-side record and
its mappings, the favorite presence rows, and the alias cache — because each
has its own table and its own writer.

Three of the declared sorts order by something ``artists`` does not store:
``track_count`` is a count over ``track_artists``, ``play_count`` is a sum over
the tracks that those credits name, and ``favorited_at`` lives on
``artist_favorites``. They are declared ``computed``, and the repository
attaches the expression each one orders by: the two totals are grouped
aggregates, outer-joined on their own sort, and the favorite timestamp is a
correlated subquery. The listing selects the sort column beside each row, and
the cursor value is that column on the last row. The keyset declaration is
otherwise identical, so paging, cursors and the NULL tail all behave as they do
for a stored column.
"""

from collections.abc import Awaitable, Collection, Mapping, Sequence
from datetime import datetime
from typing import Final, Literal, Protocol, TypedDict
from uuid import UUID

from attrs import define

from src.domain.entities.artist import (
    Artist,
    ArtistAlias,
    ArtistKind,
    ConnectorArtist,
)
from src.domain.entities.shared import SortKey
from src.domain.matching.artist_equivalence import ArtistEquivalence
from src.domain.matching.artist_resolution import ArtistCreditSource
from src.domain.repositories.connector_record import (
    ConnectorRecordRepositoryProtocol,
)
from src.domain.repositories.keyset import KeysetSort, sorts
from src.domain.repositories.minting import MinterProtocol

type ArtistSortBy = Literal[
    "play_count_desc",
    "play_count_asc",
    "name_asc",
    "name_desc",
    "track_count_desc",
    "track_count_asc",
    "favorited_at_desc",
]

DEFAULT_ARTIST_SORT: Final[ArtistSortBy] = "play_count_desc"

# The one artist sort registry: the repository orders and seeks by it, the
# cursor codec encodes by it. ``sorts`` stamps each entry's wire key.
ARTIST_SORTS: Final[Mapping[ArtistSortBy, KeysetSort]] = sorts({
    # A total is never NULL, and an artist with no plays has zero.
    "play_count_desc": KeysetSort("play_count", "desc", computed=True),
    "play_count_asc": KeysetSort("play_count", "asc", computed=True),
    "name_asc": KeysetSort("name", "asc"),
    "name_desc": KeysetSort("name", "desc"),
    # A count is never NULL, and a favorite with no library track counts zero.
    "track_count_desc": KeysetSort("track_count", "desc", computed=True),
    "track_count_asc": KeysetSort("track_count", "asc", computed=True),
    # NULL for an artist the user has not favorited, so the tail is ordered.
    "favorited_at_desc": KeysetSort(
        "favorited_at", "desc", nullable=True, is_datetime=True, computed=True
    ),
})


class ArtistListingPage(TypedDict):
    """Result shape for paginated artist listing queries.

    The side maps are batched over the page's ids — never one query per row —
    because the list page renders a track count, a play count, a favorite star
    and the service badges on every row.
    """

    artists: list[Artist]
    total: int | None  # None when the count was skipped (cursor pages)
    track_counts: dict[UUID, int]
    play_counts: dict[UUID, int]
    favorited_ids: set[UUID]
    connector_names: dict[UUID, list[str]]
    # The last row's (sort value, id); None on the last page.
    next_page_key: tuple[object, UUID] | None


@define(frozen=True, slots=True)
class ArtistIdentity:
    """What MusicBrainz says one canonical artist is."""

    artist_id: UUID
    mbid: str
    kind: ArtistKind | None


class ArtistRepositoryProtocol(Protocol):
    """Repository interface for canonical artist persistence."""

    def get_artist_by_id(
        self, artist_id: UUID, *, user_id: str
    ) -> Awaitable[Artist | None]:
        """Get one artist, scoped to the user. None when absent or another tenant's."""
        ...

    def save_artists(self, artists: Sequence[Artist]) -> Awaitable[list[Artist]]:
        """Insert a batch of new canonical artists, returning them in input order.

        One multi-row INSERT. Ids are the entity's own — ``Artist.id`` is
        minted by the domain, so the caller already knows what it wrote.
        """
        ...

    def discard(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[None]:
        """Delete a batch of canonical artists. Their mappings and favorites go too."""
        ...

    def list_artists(
        self,
        *,
        user_id: str,
        query: str | None = None,
        favorites_only: bool = False,
        sort_by: ArtistSortBy = DEFAULT_ARTIST_SORT,
        limit: int = 50,
        offset: int = 0,
        after_value: SortKey | None = None,
        after_id: UUID | None = None,
        include_total: bool = True,
    ) -> Awaitable[ArtistListingPage]:
        """List the library's artists: with a library track, or favorited.

        Keyset paging engages when ``after_id`` is given and falls back to
        OFFSET otherwise, exactly as the track listing does. ``query`` is a
        substring match on the artist name.
        """
        ...

    def list_needing_enrichment(
        self,
        *,
        user_id: str,
        older_than: datetime | None = None,
        limit: int = 100,
        excluding: Collection[UUID] = (),
    ) -> Awaitable[list[Artist]]:
        """Library artists with no MBID, or an identity older than ``older_than``.

        Ordered oldest-first so a trickle-scheduled enrichment pass always
        takes the least recently touched rows. Leaves out the ones that
        ``excluding`` names.
        """
        ...

    def count_needing_enrichment(
        self, *, user_id: str, older_than: datetime | None = None
    ) -> Awaitable[int]:
        """Count the artists that :meth:`list_needing_enrichment` has to list."""
        ...

    def set_identity(
        self, identities: Sequence[ArtistIdentity], *, user_id: str
    ) -> Awaitable[None]:
        """Write the MusicBrainz anchor and kind of a batch, touching ``updated_at``.

        MusicBrainz' statement replaces the stored one: a ``None`` kind clears
        the kind.
        """
        ...

    def touch(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[int]:
        """Move ``updated_at`` on a batch — the enrichment "seen, nothing found" mark.

        Returns how many of the batch are there. They stay locked.
        """
        ...

    def lock(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[set[UUID]]:
        """Lock a batch until the transaction ends, in the order every batch uses.

        Returns the ids that are there.
        """
        ...

    def count_tracks_by_artist(
        self, artist_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, int]]:
        """Count the library tracks that credit each artist in one grouped query."""
        ...

    def count_plays_by_artist(
        self, artist_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, int]]:
        """Sum the plays of each artist's credited tracks in one grouped query.

        A track that credits the artist twice counts once. An artist with no
        plays is 0.
        """
        ...


type ArtistConnectorRepositoryProtocol = ConnectorRecordRepositoryProtocol[
    ConnectorArtist, Artist
]

type ArtistMinterProtocol = MinterProtocol[ArtistCreditSource]


class ArtistFavoriteRepositoryProtocol(Protocol):
    """Presence rows for the artists a user favorited.

    Mixd-only curation: the row exists while the artist is favorited and is
    deleted when it is not, so every method here reads or writes presence.
    """

    def favorite(self, artist_id: UUID, *, user_id: str) -> Awaitable[bool]:
        """Favorite an artist. True when the row was created, False when it existed."""
        ...

    def unfavorite(self, artist_id: UUID, *, user_id: str) -> Awaitable[bool]:
        """Unfavorite an artist. True when a row was deleted."""
        ...

    def get_favorite_status_batch(
        self, artist_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[set[UUID]]:
        """Which of the given artists are favorited — one query for a page of rows."""
        ...

    def get_favorite_artist_ids(self, *, user_id: str) -> Awaitable[frozenset[UUID]]:
        """Every favorited artist id, for filters that need the whole set."""
        ...


class ArtistAliasRepositoryProtocol(Protocol):
    """The per-connector-artist alias cache.

    Aliases hang off the connector record, so nothing here is user-scoped —
    the table is a shared cache exactly like ``connector_artists``.
    """

    def replace_aliases(
        self, connector_artist_ids: Sequence[UUID], aliases: Sequence[ArtistAlias]
    ) -> Awaitable[int]:
        """Replace the aliases of a batch of connector artists, returning the row count.

        Each alias names its own connector artist; one of the batch that no
        alias names is left with none. A refresh is a replacement, not a merge:
        MusicBrainz can retire an alias, and a merge would keep serving it
        forever.
        """
        ...

    def find_connector_artist_ids_by_alias(
        self, names: Sequence[str]
    ) -> Awaitable[dict[str, list[UUID]]]:
        """Connector artists carrying any of these names as an alias.

        Case-insensitive on ``name`` and keyed by the caller's own spelling, so
        a lookup reads back under the string it asked with.
        """
        ...

    def get_artist_equivalence(
        self, names: Sequence[str | None]
    ) -> Awaitable[ArtistEquivalence]:
        """The alias groups covering a batch's credited artist names.

        Two queries for the whole batch, never one per name. One connector
        artist is one group, and a spelling two cached artists state names
        neither. The empty equivalence when the batch credits nobody or no
        cached alias reaches any of its names, so the matcher compares plain
        strings. A missing or blank name is skipped.
        """
        ...


__all__ = [
    "ARTIST_SORTS",
    "DEFAULT_ARTIST_SORT",
    "ArtistAliasRepositoryProtocol",
    "ArtistConnectorRepositoryProtocol",
    "ArtistFavoriteRepositoryProtocol",
    "ArtistIdentity",
    "ArtistListingPage",
    "ArtistMinterProtocol",
    "ArtistRepositoryProtocol",
    "ArtistSortBy",
]
