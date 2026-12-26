"""Track repository + identity/merge service protocols.

Split from the former monolithic ``interfaces.py``.
"""

from collections.abc import Awaitable, Mapping, Sequence
from typing import TYPE_CHECKING, Final, Literal, Protocol, TypedDict
from uuid import UUID

from attrs import define

from src.domain.entities import (
    Track,
)
from src.domain.entities.shared import SortKey
from src.domain.matching.artist_equivalence import (
    EMPTY_EQUIVALENCE,
    ArtistEquivalence,
)
from src.domain.matching.types import (
    MatchResultsById,
    ProgressCallback,
    ProviderMatchResult,
)
from src.domain.repositories.keyset import KeysetSort, sorts
from src.domain.repositories.resolution import SupersessionEdge

if TYPE_CHECKING:
    from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class PlayFilters:
    """Play-derived narrowing for a track listing; all bounds are AND-ed.

    The contradictory combinations are rejected here rather than reaching the
    database as a WHERE clause no row can satisfy — a caller asking for both
    "never played" and "10+ plays" has a bug, and an empty page hides it.
    """

    min_plays: int | None = None
    played_within: int | None = None
    not_played_within: int | None = None
    never_played: bool = False

    def __attrs_post_init__(self) -> None:
        if self.never_played and (
            self.min_plays is not None
            or self.played_within is not None
            or self.not_played_within is not None
        ):
            raise ValueError(
                "never_played cannot combine with another play filter — a track "
                "with zero plays has no play count or last-played date to match"
            )
        # A band like "played within 2 years but not within a week" is valid;
        # the reverse asks for a track played recently and not recently.
        if (
            self.played_within is not None
            and self.not_played_within is not None
            and self.not_played_within >= self.played_within
        ):
            raise ValueError(
                f"not_played_within ({self.not_played_within}d) must be shorter "
                f"than played_within ({self.played_within}d) to describe a range"
            )


#: Shared "no play narrowing" default — frozen, so one instance is safe.
NO_PLAY_FILTERS: Final = PlayFilters()


# Which tracks a listing reads: the ones in the library, the ones outside it, or both.
type LibraryScope = Literal["in", "out", "all"]

DEFAULT_LIBRARY_SCOPE: Final[LibraryScope] = "in"


@define(frozen=True, slots=True)
class LibraryTotals:
    """Sums over the library tracks of a batch of artists or albums.

    Each one of the batch has a number, also when it is zero.
    """

    track_counts: dict[UUID, int]
    play_counts: dict[UUID, int]


class TrackFacets(TypedDict):
    """Per-facet counts scoped to the currently-applied filters.

    Counts are *contextual with self* — every active filter (including the
    one being counted) is applied. Simpler and faster than peel-away-self
    semantics; revisit if user feedback demands the Algolia shape.
    """

    preference: dict[str, int]  # "star"|"yah"|"hmm"|"nah"|"unrated" → count
    liked: dict[str, int]  # "true"|"false" → count
    connector: dict[str, int]


# No artist sort: ordering by the denormalized ``artists_text`` blob sorts by
# the joined display string ("Bowie, Eno" ≠ "Eno, Bowie"), which is a different
# thing from sorting by artist. It returns with first-class artists (v0.12.1).
type TrackSortBy = Literal[
    "title_asc",
    "title_desc",
    "added_desc",
    "added_asc",
    "duration_asc",
    "duration_desc",
    "plays_desc",
    "plays_asc",
    "last_played_desc",
    "last_played_asc",
]

DEFAULT_TRACK_SORT: Final[TrackSortBy] = "last_played_desc"

# The one sort registry: the repository orders and seeks by it, the cursor
# codec encodes by it. Keys are typed by the alias so a typo fails the type
# checker; ``sorts`` stamps each entry's wire key from its mapping key, and
# the unit suite checks that columns and flags agree with the ORM model.
TRACK_SORTS: Final[Mapping[TrackSortBy, KeysetSort]] = sorts({
    "title_asc": KeysetSort("title", "asc"),
    "title_desc": KeysetSort("title", "desc"),
    "added_desc": KeysetSort("created_at", "desc", is_datetime=True),
    "added_asc": KeysetSort("created_at", "asc", is_datetime=True),
    "duration_asc": KeysetSort("duration_ms", "asc", nullable=True),
    "duration_desc": KeysetSort("duration_ms", "desc", nullable=True),
    "plays_desc": KeysetSort("play_count", "desc"),
    "plays_asc": KeysetSort("play_count", "asc"),
    "last_played_desc": KeysetSort(
        "last_played_at", "desc", nullable=True, is_datetime=True
    ),
    "last_played_asc": KeysetSort(
        "last_played_at", "asc", nullable=True, is_datetime=True
    ),
})


class TrackListingPage(TypedDict):
    """Result shape for paginated track listing queries."""

    tracks: list[Track]
    total: int | None  # None when count was skipped (cursor-paginated pages)
    liked_track_ids: set[UUID]
    # The listed tracks that are not in the library.
    outside_library_ids: set[UUID]
    # The last row's (sort value, id); None on the last page. The value's
    # concrete type follows the active sort column — str (title), int
    # (duration_ms, play_count), datetime (created_at, last_played_at), or None
    # in a nullable column's tail — and is opaque here; the application layer's
    # PageCursor encodes/decodes it for the wire.
    next_page_key: tuple[object, UUID] | None
    # Facet counts over the current filter set. None when not requested.
    facets: TrackFacets | None


class TrackRepositoryProtocol(Protocol):
    """Repository interface for track persistence operations."""

    def acquire_ingest_lock(self, user_id: str) -> Awaitable[None]:
        """Take the user's canonical-track ingest lock for the open transaction.

        An orchestrator that probes the table before it writes takes this
        first, so the probe's answers hold until its ``save_tracks``.
        """
        ...

    def save_track(self, track: Track) -> Awaitable[Track]:
        """Persist one track: optimistic-locked update, or the one-row insert."""
        ...

    def fill_blank_metadata(self, fills: Sequence[Track]) -> Awaitable[list[Track]]:
        """Fill blank descriptive columns on persisted tracks, one statement per batch.

        Only ``duration_ms``, ``album`` and ``release_date``, and only where
        the row holds NULL: a value the row already has is never overwritten.
        Optimistic-locked like ``save_track`` — a track whose version moved
        raises ``OptimisticLockError``. Returns the tracks at their bumped
        version, in input order.
        """
        ...

    def save_tracks(self, tracks: Sequence[Track]) -> Awaitable[list[Track]]:
        """Insert a batch of new canonical tracks, returning them in input order.

        Repositories only persist: a track whose identity key (the ISRC) is
        already claimed — by the table or by an earlier row of the batch —
        raises ``IdentityKeyClaimedError`` instead of being merged. Which canonical an incoming row belongs to is decided
        upstream by ``domain.matching.canonical_resolution``.
        """
        ...

    def get_by_id(
        self, id_: UUID, load_relationships: list[str] | None = None
    ) -> Awaitable[Track]:
        """Get track by ID (unscoped — for infrastructure-internal use only)."""
        ...

    def get_track_by_id(
        self,
        track_id: UUID,
        *,
        user_id: str,
        with_credits: bool = False,
    ) -> Awaitable[Track]:
        """Get track by ID, scoped to user. Raises NotFoundError if not found or wrong user.

        ``with_credits`` gives each credit its ``artist_id``. Without it, the
        credits are the stored names only.
        """
        ...

    def find_tracks_by_ids(
        self, track_ids: list[UUID], *, with_credits: bool = False
    ) -> Awaitable[dict[UUID, Track]]:
        """Find multiple tracks by their internal IDs in a single batch operation.

        Args:
            track_ids: List of internal track IDs to retrieve
            with_credits: Give each credit its ``artist_id``. Without it, the
                credits are the stored names only.

        Returns:
            Dictionary mapping track IDs to Track objects
        """
        ...

    def find_owned_ids(
        self, track_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[set[UUID]]:
        """Give the subset of ``track_ids`` that exist and belong to the user.

        Use it to authorise a batch without loading the tracks. Another user's
        track is absent, the same as one that does not exist.
        """
        ...

    def hold_existing(self, track_ids: Sequence[UUID]) -> Awaitable[set[UUID]]:
        """Give the subset of ``track_ids`` that exist, and keep it from being deleted.

        Use it before writes that refer to tracks which were read long ago. The hold
        ends with the transaction. A track that is being deleted now is left out.
        """
        ...

    def find_outside_library_ids(
        self, track_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[set[UUID]]:
        """Give the subset of the user's ``track_ids`` that is not in the library.

        A track is in the library when it has a counted play, a like, a playlist
        entry, a preference or a tag.
        """
        ...

    def move_references_to_track(self, from_id: UUID, to_id: UUID) -> Awaitable[None]:
        """Move all foreign key references from one track to another.

        Playlist tracks, canonical plays, the connector-play ledger those plays
        project from, likes and preferences. The destination takes the source's
        album when it has none and both belong to one user.

        Handles conflict resolution for likes where both tracks have entries
        for the same service (keeps the most recently synced state).

        The ledger is not optional: a ``connector_plays`` row left on the
        source track is CASCADE-deleted when the track is, so the caller that
        deletes it afterwards would lose the observations canonical history is
        replayable from.

        Args:
            from_id: Source track ID whose references will be moved.
            to_id: Destination track ID that will receive the references.
        """
        ...

    def merge_mappings_to_track(
        self, from_id: UUID, to_id: UUID
    ) -> Awaitable[list[SupersessionEdge]]:
        """Merge connector mappings from one track to another, append-only.

        Handles two cases:
        - Same connector + same external ID: the loser is *retired* into the
          winner (``conflation``), never deleted — the history of a merged
          mapping outlives the track it was merged from.
        - Same connector + different external IDs: keep both, destination's
          stays primary.

        Superseded rows follow their track and are otherwise untouched; no
        decision field is rewritten in place on any row.

        Args:
            from_id: Source track ID whose mappings will be merged.
            to_id: Destination track ID that will receive the mappings.

        Returns:
            The conflation edges, for the caller to record as events.
        """
        ...

    def merge_metrics_to_track(self, from_id: UUID, to_id: UUID) -> Awaitable[None]:
        """Merge track metrics from one track to another with conflict resolution.

        For duplicate (connector_name, metric_type) pairs, keeps the most
        recently collected value.

        Args:
            from_id: Source track ID whose metrics will be merged.
            to_id: Destination track ID that will receive the metrics.
        """
        ...

    def hard_delete_track(self, track_id: UUID) -> Awaitable[None]:
        """Permanently delete a track record from the database.

        This bypasses soft-delete and removes the row entirely. Should only be
        used after all references have been moved away (e.g., during merge).

        Args:
            track_id: ID of the track to permanently delete.
        """
        ...

    def list_tracks(
        self,
        *,
        user_id: str,
        query: str | None = None,
        liked: bool | None = None,
        connector: str | None = None,
        artist_id: UUID | None = None,
        album_id: UUID | None = None,
        preference: str | None = None,
        tags: Sequence[str] | None = None,
        tag_mode: Literal["and", "or"] = "and",
        namespace: str | None = None,
        play_filters: PlayFilters = NO_PLAY_FILTERS,
        library: LibraryScope = DEFAULT_LIBRARY_SCOPE,
        sort_by: TrackSortBy = DEFAULT_TRACK_SORT,
        limit: int = 50,
        offset: int = 0,
        after_value: SortKey | None = None,
        after_id: UUID | None = None,
        include_total: bool = True,
        include_facets: bool = False,
    ) -> Awaitable[TrackListingPage]:
        """List tracks with optional search, filters, sorting, and pagination.

        Supports both offset-based and keyset (cursor) pagination. When
        ``after_value`` and ``after_id`` are provided, keyset pagination
        seeks directly to the next page in O(1). Falls back to OFFSET otherwise.

        Args:
            query: Text search across title, artist, album.
            liked: Filter by canonical liked status (liked on any service).
            connector: Filter by connector mapping presence.
            artist_id: Filter to tracks carrying any credit resolved to this
                canonical artist — the artist detail page's track table.
            album_id: Filter to the tracks of this canonical album.
            tags: Filter to tracks carrying the given tag(s). When set,
                ``tag_mode`` picks intersection ("and") or union ("or") semantics.
            tag_mode: Combine multi-tag filters. ``"and"`` returns tracks
                carrying every listed tag; ``"or"`` returns tracks carrying
                any listed tag. Ignored when ``tags`` is None.
            namespace: Filter to tracks carrying any tag whose namespace
                matches (e.g. ``"mood"`` → any ``mood:*`` tag).
            library: The library's tracks, the ones outside it, or both. A
                caller that must find a track wherever it is passes ``"all"``.
            sort_by: Sort field and direction.
            limit: Maximum tracks to return.
            offset: Number of tracks to skip (ignored when keyset params present).
            after_value: Sort column value of the last row from the previous page.
            after_id: Primary key of the last row from the previous page.
            include_total: Whether to run the count query. False skips it and returns
                total=None (useful for cursor-paginated pages where the frontend
                already has the total from page 1).

        Returns:
            TrackListingPage with tracks, total, liked_track_ids,
            outside_library_ids, and next_page_key.
        """
        ...

    def set_credit_artist_ids(
        self, assignments: Sequence[tuple[UUID, int, UUID]], *, user_id: str
    ) -> Awaitable[int]:
        """Resolve credits to canonical artists, filling only the empty ones.

        Args:
            assignments: ``(track_id, position, artist_id)`` triples.
            user_id: Owner's user ID.

        Returns:
            How many credit rows were filled. A credit that already names an
            artist is left alone, so a re-run of the same batch returns 0.
        """
        ...

    def find_tracks_by_title_artist(
        self,
        pairs: list[tuple[str, str]],
        *,
        user_id: str,
        artist_equivalence: ArtistEquivalence = EMPTY_EQUIVALENCE,
        with_credits: bool = False,
    ) -> Awaitable[dict[tuple[str, str], Track]]:
        """Find existing tracks by (title, first_artist) pairs (case-insensitive).

        Args:
            pairs: List of (title, first_artist_name) tuples to search for.
            artist_equivalence: The batch's alias groups. A pair no track
                answers under its own artist spelling also matches a track
                credited to another name in its artist's group.
            with_credits: Give each credit its ``artist_id``. Without it, the
                credits are the stored names only.

        Returns:
            Dict keyed by lowercased (title, artist) → Track.
        """
        ...

    def find_tracks_by_isrcs(
        self, isrcs: list[str], *, user_id: str, with_credits: bool = False
    ) -> Awaitable[dict[str, Track]]:
        """Batch lookup tracks by ISRC.

        Args:
            isrcs: Normalized ISRC strings to search for.
            with_credits: Give each credit its ``artist_id``. Without it, the
                credits are the stored names only.

        Returns:
            Dict keyed by ISRC → Track.
        """
        ...

    def find_duplicate_tracks_by_fingerprint(
        self, *, user_id: str
    ) -> Awaitable[list[dict[str, object]]]:
        """Find tracks with identical (title, first_artist, album) tuples.

        Returns:
            List of dicts with title, artist, album, track_ids, count.
        """
        ...


class TrackIdentityServiceProtocol(Protocol):
    """Service interface for track identity resolution operations.

    This protocol defines the interface for resolving track identities across
    music services. It abstracts the implementation details of identity resolution
    to support Clean Architecture dependency inversion.
    """

    def get_raw_external_matches(
        self,
        tracks: list[Track],
        connector: str,
        connector_instance: object,
        progress_callback: ProgressCallback | None = None,
        **additional_options: object,
    ) -> Awaitable[ProviderMatchResult]:
        """Get raw matches from external providers without business logic.

        Args:
            tracks: Tracks to get raw matches for (must have database IDs).
            connector: Target connector name.
            connector_instance: Connector implementation.
            progress_callback: Optional async callback invoked with
                (completed_count, total, description) after each matching phase.
            **additional_options: Options forwarded to providers.

        Returns:
            The raw match data by track ID, the failures with their reasons, and
            what ended the search early, if anything did.

        Raises:
            ValueError: If the connector finds no songs.
        """
        ...

    def get_existing_identity_mappings(
        self, track_ids: list[UUID], connector: str
    ) -> Awaitable[MatchResultsById]:
        """Retrieve existing identity mappings from database.

        Args:
            track_ids: Track IDs to check for existing mappings.
            connector: Target connector name.

        Returns:
            Track IDs mapped to MatchResult objects for existing identity mappings.
        """
        ...

    def persist_identity_mappings(
        self, matches: MatchResultsById, connector: str
    ) -> Awaitable[MatchResultsById]:
        """Save identity mappings to database.

        Args:
            matches: Track IDs mapped to MatchResult objects.
            connector: Target connector name.

        Returns:
            The matches that are stored now. A pair that the user refused, or an
            id that they gave to another track, is not.
        """
        ...


class TrackMergeServiceProtocol(Protocol):
    """Service interface for track merging operations."""

    def merge_tracks(
        self, winner_id: UUID, loser_id: UUID, uow: UnitOfWorkProtocol
    ) -> Awaitable[Track]:
        """Merge two canonical tracks by moving references and soft-deleting loser.

        Args:
            winner_id: Track ID that will keep all references.
            loser_id: Track ID that will be soft-deleted.
            uow: Unit of work for transaction management.

        Returns:
            Winner track after merge.
        """
        ...
