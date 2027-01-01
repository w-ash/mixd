"""Connector track/playlist repository + service-provider protocols.

Split from the former monolithic ``interfaces.py``.
"""

from collections.abc import Awaitable, Collection, Mapping, Sequence
from datetime import datetime
from typing import Protocol, Self, TypedDict, overload
from uuid import UUID

from attrs import define

from src.domain.entities import (
    ConnectorAlbumPlacement,
    ConnectorArtistCredit,
    ConnectorPlaylist,
    ConnectorTrack,
    Track,
    TrackMapping,
)
from src.domain.entities.connector import Capability, Connection, ConnectorDescriptor
from src.domain.entities.playlist import (
    ConnectorPlaylistLabel,
    ConnectorPlaylistSummary,
)
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.entities.track_mapping import MappingOrigin, MatchMethod
from src.domain.matching.album_enrichment import AlbumPayload
from src.domain.matching.canonical_resolution import ResolutionEvidence
from src.domain.repositories.mapping import (
    ElectionMode,
    PrimaryCandidate,
    PrimaryVacancyRepair,
)


@define(frozen=True, slots=True)
class ConnectorMappingSpec:
    """A single track→connector mapping request for batch mapping.

    Replaces the former 7-element positional tuple consumed by
    ``map_tracks_to_connectors``. Named fields remove the silent field-order
    coupling between the method's two unpack sites — adding a field no longer
    means re-checking every positional constructor.
    """

    track: Track
    connector: str
    connector_id: str
    match_method: MatchMethod
    confidence: int
    metadata: dict[str, object] | None = None
    confidence_evidence: dict[str, object] | None = None
    # The connector's own credits for the ``connector_tracks`` row this
    # mapping names — the service's artist ids ride on them. ``None`` means
    # the caller holds no service payload (a review stub, a Last.fm mapping
    # written from a canonical) and the row's credits are the track's
    # names with no ids.
    credits: tuple[ConnectorArtistCredit, ...] | None = None
    # The album edition and position the payload states for that same row.
    # ``None`` means the caller holds no service payload, or the service has
    # no album id; the album the row already stores then stays.
    album: ConnectorAlbumPlacement | None = None
    # Part of the asserted decision rather than a follow-up UPDATE (v0.10.2):
    # origin is one of the four fields that decide whether a re-assertion
    # supersedes the incumbent, so setting it afterwards would write the
    # supersession against the wrong value — and the old follow-up statement
    # matched on (track, connector) and flipped sibling mappings with it.
    origin: MappingOrigin = "automatic"
    # Should this mapping own primacy for its (track, connector) pair? A flag
    # here rather than a parallel ``(track_id, connector, connector_id)`` list
    # alongside the specs: that list could only ever repeat identifiers the
    # spec already carries, and the two had to be kept in step by hand. Not
    # every mapping wants it — a relinked Spotify track's stale-id mapping is
    # written precisely so it will *not* hold primacy — hence the default.
    primary: bool = False

    @classmethod
    def priced(
        cls,
        track: Track,
        connector: str,
        connector_id: str,
        evidence: ResolutionEvidence,
        *,
        metadata: dict[str, object] | None,
        primary: bool,
        credits: tuple[ConnectorArtistCredit, ...] | None = None,
    ) -> Self:
        """A mapping asserting a planner decision, priced as the planner priced it."""
        return cls(
            track=track,
            connector=connector,
            connector_id=connector_id,
            match_method=evidence.method,
            confidence=evidence.confidence,
            metadata=metadata,
            confidence_evidence=evidence.evidence,
            credits=credits,
            primary=primary,
        )


@define(frozen=True, slots=True)
class PrimaryMappingDetail:
    """Provenance of a track's primary mapping for one connector.

    Carries the stored confidence and match method alongside the external id
    so the identity fast path re-asserts real provenance instead of a
    synthetic constant (v0.8.18 FM1b).
    """

    connector_id: str
    confidence: int
    match_method: MatchMethod


class MatchMethodStatRow(TypedDict):
    """Aggregated statistics for a single match_method + connector_name combination."""

    match_method: str
    connector_name: str
    total_count: int
    recent_count: int  # within recent_days window
    avg_confidence: float
    min_confidence: int
    max_confidence: int
    # Confidence-band distribution (mirrors SQL pack Q1): reject <50,
    # review 50-84, accept 85-99, certain =100 (the FM1a inflation band).
    band_reject: int
    band_review: int
    band_accept: int
    band_certain: int


class FullMappingInfo(TypedDict):
    """Complete mapping data for track detail views including connector track metadata."""

    mapping_id: UUID
    connector_name: str
    connector_track_id: str
    match_method: str
    confidence: int
    origin: str
    is_primary: bool
    connector_track_title: str
    connector_track_artists: list[str]


class ConnectorRepositoryProtocol(Protocol):
    """Repository interface for connector track mapping operations."""

    def get_full_mappings_for_track(
        self, track_id: UUID, *, user_id: str
    ) -> Awaitable[list[FullMappingInfo]]:
        """Get all mappings for a track with full connector track metadata.

        Returns ALL mappings (not just primary), joined with connector track
        title/artists so the UI can show what each service calls the track.

        Args:
            track_id: Internal canonical track ID.

        Returns:
            List of FullMappingInfo dicts with complete provenance data.
        """
        ...

    def map_track_to_connector(
        self,
        track: Track,
        connector: str,
        connector_id: str,
        match_method: MatchMethod,
        confidence: int,
        metadata: dict[str, object] | None = None,
        confidence_evidence: dict[str, object] | None = None,
        auto_set_primary: bool = True,
        origin: MappingOrigin = "automatic",
    ) -> Awaitable[Track]:
        """Map an existing track to a connector.

        Args:
            track: The track to map
            connector: Service name (e.g., "spotify", "lastfm")
            connector_id: External track ID
            match_method: How the match was determined
            confidence: Match confidence score
            metadata: Optional service-specific metadata
            confidence_evidence: Optional evidence for the confidence score
            auto_set_primary: Whether to automatically set this as the primary mapping
            origin: Mapping origin — "automatic" (default) or "manual_override"

        Returns:
            The updated track object
        """
        ...

    def map_tracks_to_connectors(
        self,
        mappings: list[ConnectorMappingSpec],
        *,
        connector_track_ids: Mapping[tuple[str, str], UUID] | None = None,
    ) -> Awaitable[list[Track]]:
        """Batch-map multiple tracks to connectors in a single operation.

        Args:
            mappings: Mapping specs, each pairing a track with its connector,
                external id, match method, confidence, optional
                metadata/confidence evidence, and whether it takes primacy
                (``ConnectorMappingSpec.primary``).
            connector_track_ids: ``(connector, external id) -> id`` for
                connector-track rows the caller already upserted from the
                service payload. When given, the payload rows are left
                untouched — a reuse must not overwrite what the service said
                with the canonical's own metadata.

        Returns:
            List of Track objects updated with external service connections,
            one per spec in spec order.
        """
        ...

    def list_unlinked_credit_sources(
        self,
        *,
        user_id: str,
        after_track_id: UUID | None = None,
        limit: int = 500,
    ) -> Awaitable[list[tuple[Track, ConnectorTrack]]]:
        """Tracks whose credits are unminted, paired with the payload that can mint them.

        A track qualifies when it carries a credit with no ``artist_id`` and
        its live primary mapping leads to a connector track whose own credits
        carry at least one service artist id. The pair is what the minter
        takes: the canonical to fill credits on, and the payload whose
        ``artists`` name the connector artist records.

        Keyset over ``tracks.id`` — ``after_track_id`` resumes a paged walk,
        and a page is whole tracks, never a track split across two pages. One
        page is one query; both credit collections arrive eager-loaded.
        """
        ...

    def list_unidentified_records(
        self, connector: str, *, user_id: str
    ) -> Awaitable[list[str]]:
        """The service's ids of the songs whose artists it can still identify.

        A song has a credit with no ``artist_id``, and its live primary record
        on this service has a credit without an artist id. One that waits after
        a read that did not find them all is left out.
        """
        ...

    def count_unlinked_credit_sources(self, *, user_id: str) -> Awaitable[int]:
        """How many tracks :meth:`list_unlinked_credit_sources` would hand back."""
        ...

    def get_primary_mapping_details(
        self, track_ids: list[UUID], connector: str
    ) -> Awaitable[dict[UUID, PrimaryMappingDetail]]:
        """Get primary-mapping provenance (id, confidence, method) per track.

        A primary-only track→connector join, widened with the mapping row's
        stored confidence and match method — the identity fast path reads these
        instead of synthesizing a constant.

        Args:
            track_ids: Track IDs to look up.
            connector: Connector name (required — one detail per track).

        Returns:
            Dictionary mapping track_id to its primary mapping's detail.
        """
        ...

    def get_identifiers_on(
        self, connector: str, track_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, tuple[str, ...]]]:
        """Every id that a service has for each track, the primary one first.

        A track has several when several of the service's records are mapped to it. One
        without an id is left out.
        """
        ...

    def find_track_ids(
        self, connector: str, identifiers: Collection[str], *, user_id: str
    ) -> Awaitable[dict[str, UUID]]:
        """The user's track for each of a service's ids. One without a track is absent."""
        ...

    @overload
    def get_connector_metadata(
        self,
        track_ids: list[UUID],
        connector: str,
        metadata_field: None = ...,
    ) -> Awaitable[dict[UUID, JsonDict]]: ...

    @overload
    def get_connector_metadata(
        self,
        track_ids: list[UUID],
        connector: str,
        metadata_field: str,
    ) -> Awaitable[dict[UUID, JsonValue]]: ...

    def get_connector_metadata(
        self,
        track_ids: list[UUID],
        connector: str,
        metadata_field: str | None = None,
    ) -> Awaitable[dict[UUID, JsonDict] | dict[UUID, JsonValue]]:
        """Get connector metadata for tracks from primary mappings only.

        Returns metadata from the primary mapping for each track-connector pair.
        When ``metadata_field`` is None, returns the full ``JsonDict`` per track.
        When set, extracts that specific field's value (which is itself a ``JsonValue``).
        """
        ...

    def find_tracks_by_connectors(
        self,
        connections: list[tuple[str, str]],
        *,
        user_id: str,
        with_credits: bool = False,
    ) -> Awaitable[dict[tuple[str, str], Track]]:
        """Find tracks by connector name and ID in bulk.

        Args:
            connections: List of (connector, connector_id) tuples
            user_id: Owner's user ID.
            with_credits: Give each credit its ``artist_id``. Without it, the
                credits are the stored names only.

        Returns:
            Dictionary mapping (connector, connector_id) tuples to Track objects
        """
        ...

    def find_tracks_by_connector_track_ids(
        self,
        connector_track_ids: Sequence[UUID],
        *,
        user_id: str,
        with_credits: bool = False,
    ) -> Awaitable[dict[UUID, Track]]:
        """The canonical each ``connector_tracks`` row id is live-mapped to.

        Keyed by connector track id; a row with no live mapping for this
        user is absent. The form for a caller that already holds the rows —
        ``find_tracks_by_connectors`` is the same lookup from external ids.
        ``with_credits`` gives each credit its ``artist_id``; without it, the
        credits are the stored names only.
        """
        ...

    def upsert_connector_tracks(
        self, connector: str, tracks: Sequence[ConnectorTrack]
    ) -> Awaitable[dict[str, ConnectorTrack]]:
        """Store one ``connector_tracks`` row per external id (last occurrence wins).

        Returns the stored rows keyed by external identifier, each carrying
        the database id that mappings and reviews reference.
        """
        ...

    def touch_last_seen(
        self, connector: str, connector_track_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[None]:
        """Stamp ``last_seen_at`` on the live mappings of re-encountered payloads.

        Freshness only — confidence and origin are never touched.
        """
        ...

    def store_album_payloads(
        self, connector: str, payloads: Sequence[AlbumPayload]
    ) -> Awaitable[int]:
        """Store a service's full albums, their credits, and their track positions.

        A position fills only a stored track that has none, and never moves one
        that is on another album record. Returns how many tracks were placed.
        """
        ...

    def ensure_connector_tracks(
        self,
        connector_name: str,
        tracks_data: Sequence[Mapping[str, object]],
    ) -> Awaitable[dict[tuple[str, str], UUID]]:
        """Ensure connector_tracks rows exist, returning a (name, external_id) -> UUID map.

        Each dict in tracks_data must have keys: connector_id, title, artists (list[str]).
        Optional keys: album, duration_ms, isrc, release_date, raw_metadata.

        Upserts on (connector_name, connector_track_identifier). Idempotent — safe
        to call for tracks that already have connector_tracks rows.

        Args:
            connector_name: Service name (e.g., "spotify", "lastfm").
            tracks_data: List of dicts with connector track metadata.

        Returns:
            Mapping of (connector_name, external_id) to database UUID.
        """
        ...

    def ensure_primaries(
        self, candidates: Sequence[PrimaryCandidate], *, mode: ElectionMode
    ) -> Awaitable[list[PrimaryCandidate]]:
        """Elect the named mapping primary for each (track, connector) pair.

        The one election every writer and repair goes through. ``fill``
        promotes only where the pair has no live primary — a user pin or an
        automatic incumbent stays. ``reset`` deposes the pair's live primaries
        first, then elects: "make *this* one the primary", which is what a
        writer that has just named the identifier means. A stale-id mapping is
        never elected in either mode. Runs under a savepoint and raises on
        failure rather than reporting ``False``.

        Args:
            candidates: ``(track_id, connector_name, connector_track_id)``
                triples; ``connector_track_id`` is the connector track's
                database id, not the external identifier.
            mode: See :data:`~src.domain.repositories.mapping.ElectionMode`.

        Returns:
            The candidates promoted. A ``fill`` over an occupied pair
            promotes nothing and is not an error.
        """
        ...

    def get_mapping_by_id(
        self, mapping_id: UUID, *, user_id: str
    ) -> Awaitable[TrackMapping | None]:
        """Get a single live track mapping by its database ID, scoped to user.

        A superseded mapping reads as absent; ``get_supersession_chain`` is the
        way to ask for history.

        Args:
            mapping_id: Database ID of the mapping row.
            user_id: Authenticated user ID for ownership scoping.

        Returns:
            TrackMapping domain entity if found and owned by user, None otherwise.
        """
        ...

    def get_supersession_chain(
        self, mapping_id: UUID, *, user_id: str, max_depth: int = 32
    ) -> Awaitable[list[TrackMapping]]:
        """Walk a mapping's supersession chain forward, oldest first.

        Answers "what did we used to believe, and what replaced it": the list
        starts at ``mapping_id`` and follows each ``superseded_by_id`` to the
        live successor. Depth-capped and cycle-guarded — a corrupted chain
        terminates instead of looping.

        Args:
            mapping_id: Database ID of the mapping to start from (live or not).
            user_id: Authenticated user ID for ownership scoping.
            max_depth: Maximum number of rows to visit.

        Returns:
            The chain in supersession order; empty when the id is unknown.
        """
        ...

    def delete_mapping(
        self, mapping_id: UUID, *, user_id: str
    ) -> Awaitable[TrackMapping]:
        """Delete a track mapping and return the pre-deletion entity.

        Args:
            mapping_id: Database ID of the mapping to delete.
            user_id: Authenticated user ID for ownership scoping.

        Returns:
            The deleted TrackMapping entity (pre-deletion snapshot).

        Raises:
            NotFoundError: If no mapping exists with the given ID.
        """
        ...

    def update_mapping_track(
        self,
        mapping_id: UUID,
        new_track_id: UUID,
        origin: str,
        *,
        user_id: str,
    ) -> Awaitable[TrackMapping]:
        """Move a mapping to a different canonical track.

        Updates track_id and origin on the mapping, resets is_primary to False
        (primary must be reassigned separately). With its own track, only the
        origin changes. One that has both already stays as it is.

        Args:
            mapping_id: Database ID of the mapping to update.
            new_track_id: Target canonical track ID.
            origin: New origin value (e.g., "manual_override").
            user_id: Ownership scope. Required rather than inferred: the
                WHERE clause this builds is the isolation, and RLS is only its
                backstop.

        Returns:
            Updated TrackMapping entity.

        Raises:
            NotFoundError: If no mapping exists with the given ID.
        """
        ...

    def count_mappings_for_connector_track(
        self, connector_track_id: UUID
    ) -> Awaitable[int]:
        """Count remaining mappings for a given connector track.

        Used by unlink to detect orphaned connector tracks.

        Args:
            connector_track_id: Database ID of the connector track.

        Returns:
            Number of mappings referencing the connector track.
        """
        ...

    def get_connector_track_by_id(
        self, connector_track_id: UUID
    ) -> Awaitable[ConnectorTrack | None]:
        """Get a connector track entity by its database ID.

        Args:
            connector_track_id: Database ID of the connector track.

        Returns:
            ConnectorTrack domain entity if found, None otherwise.
        """
        ...

    def ensure_primary_for_connector(
        self, track_id: UUID, connector_name: str
    ) -> Awaitable[None]:
        """Ensure a primary mapping exists for a (track, connector) pair.

        If electable mappings exist but none is primary, promotes the
        highest-confidence one. If a primary already exists, or no electable
        mapping remains, does nothing.

        Args:
            track_id: Canonical track ID.
            connector_name: Connector name.
        """
        ...

    def find_multiple_primary_violations(self) -> Awaitable[list[dict[str, object]]]:
        """Find tracks with more than one primary mapping per connector.

        Returns:
            List of dicts with track_id, connector_name, primary_count.
        """
        ...

    def find_missing_primary_violations(self) -> Awaitable[list[dict[str, object]]]:
        """Find tracks with mappings for a connector but none marked primary.

        Returns:
            List of dicts with track_id, connector_name, mapping_count.
        """
        ...

    def find_title_mismatches(
        self, *, user_id: str
    ) -> Awaitable[list[dict[str, object]]]:
        """Find automatic name-search mappings whose titles disagreed when made.

        Returns:
            List of dicts with track_id, mapping_id, title, connector_name,
            connector_track_identifier, title_similarity.
        """
        ...

    def repair_missing_primaries(
        self, *, user_id: str, dry_run: bool = False
    ) -> Awaitable[list[PrimaryVacancyRepair]]:
        """Elect a primary for every vacant (track, connector) pair of one user.

        The bulk sibling of ``ensure_primary_for_connector``, with the same
        selection policy (highest confidence, lowest id) and the same
        vacancy-fill guarantee: a pair that already holds a live primary is
        never touched.

        Args:
            user_id: Owner whose vacancies are repaired. Other tenants are
                untouched.
            dry_run: Select the winners and report them without writing.

        Returns:
            One entry per pair whose slot was filled (or would be, in dry-run).
        """
        ...

    def get_match_method_stats(
        self, *, user_id: str, recent_days: int = 30
    ) -> Awaitable[list[MatchMethodStatRow]]:
        """Aggregate match method statistics grouped by method and connector.

        Args:
            recent_days: Window for recent_count (mappings created within this many days).

        Returns:
            Rows ordered by total_count descending.
        """
        ...

    def count_confidence_evidence_divergence(self, *, user_id: str) -> Awaitable[int]:
        """Count mappings bumped to confidence=100 while the evidence disagrees.

        Mirrors SQL pack Q6 — ``confidence_evidence->>'final_score'`` is
        below 100 even though the stored confidence was overwritten to the
        ceiling (FM1a live corruption). NULL evidence (constant-assigned
        mappings) is excluded naturally.
        """
        ...


class ConnectorPlaylistRepositoryProtocol(Protocol):
    """Repository interface for connector playlist operations."""

    def upsert_model(
        self, connector_playlist: ConnectorPlaylist, *, user_id: str
    ) -> Awaitable[ConnectorPlaylist]:
        """Upsert a playlist that the user's own account returned.

        The user can then see the playlist, and read its cached tracks if
        ``tracks_known``. If not, tracks that another user's fetch cached stay.

        Args:
            connector_playlist: ConnectorPlaylist domain model to upsert
            user_id: User whose account returned the playlist

        Returns:
            Updated ConnectorPlaylist model
        """
        ...

    def record_write(
        self,
        connector_playlist: ConnectorPlaylist,
        entries: int | None,
        *,
        user_id: str,
    ) -> Awaitable[None]:
        """Store how many entries a playlist has after a write of mixd's.

        Its songs are not stored: the next read asks the service. ``None``: a write
        broke off, and nobody counted.
        """
        ...

    def entries_written(
        self, connector: str, identifier: str, *, since: datetime, user_id: str
    ) -> Awaitable[int | None]:
        """How many entries a playlist had after mixd's last write, if one is so new."""
        ...

    def has_stored_songs(
        self, connector: str, identifier: str, *, user_id: str
    ) -> Awaitable[bool]:
        """Whether mixd has read songs of a playlist, or put some there."""
        ...

    def lock_for_write(
        self, connector: str, identifier: str, *, user_id: str
    ) -> Awaitable[None]:
        """Wait until no other run of the user writes to the playlist or reads it.

        Another user's runs don't count: an id alone must not hold up its owner. Hold
        it from the read to the last write: the next commit gives it back.

        Raises:
            PlaylistBusyError: If the wait was too long. Nothing was written.
        """
        ...

    def lock_for_read(
        self, connector: str, identifier: str, *, user_id: str
    ) -> Awaitable[None]:
        """Wait until no run of the user writes to the playlist, and keep writers out.

        For a read that goes into mixd's own playlist: a push removes first and adds
        later. Reads don't wait for each other. The next commit gives it back.

        Raises:
            PlaylistBusyError: If the wait was too long.
        """
        ...

    def list_summaries_by_connector(
        self, connector: str, *, user_id: str
    ) -> Awaitable[list[ConnectorPlaylistSummary]]:
        """List the cached playlists that the user has seen, without items.

        Browse surfaces need the item count, not the items, so the large items
        JSONB never leaves the database. Ordered by name.
        """
        ...

    def find_by_identifiers(
        self, connector: str, identifiers: Sequence[str], *, user_id: str
    ) -> Awaitable[list[ConnectorPlaylist]]:
        """Fetch the given connector playlists, with tracks, by external identifier.

        Only versions whose tracks the user's own fetch returned. Every other
        identifier is absent: the caller must ask the service. An empty
        ``identifiers`` returns an empty list without a query.
        """
        ...

    def get_identifiers(
        self, connector: str, ids: Sequence[UUID]
    ) -> Awaitable[dict[UUID, str]]:
        """Map internal IDs to the connector's own identifiers.

        Not limited to one user, so it returns nothing else. IDs of another
        connector are absent.
        """
        ...

    def get_labels(
        self, ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, ConnectorPlaylistLabel]]:
        """Say what to call each playlist for the user, on any connector.

        The name is there only if the user has seen the playlist. Unknown IDs
        are absent.
        """
        ...

    def get_raw_metadata(
        self, connector: str, identifiers: Sequence[str], *, user_id: str
    ) -> Awaitable[dict[str, JsonDict]]:
        """What the adapter stored of each playlist that the user has seen."""
        ...

    def find_seen_names(
        self, connector: str, identifiers: Sequence[str], *, user_id: str
    ) -> Awaitable[dict[str, str]]:
        """Map the connector's identifiers to names, for playlists the user has seen."""
        ...

    def forget(
        self,
        connector: str,
        identifiers: Sequence[str] | None = None,
        *,
        user_id: str,
    ) -> Awaitable[None]:
        """Withdraw the user's access to these cached playlists, or to all."""
        ...

    def replace_user_listing(
        self,
        connector: str,
        connector_playlists: Sequence[ConnectorPlaylist],
        *,
        user_id: str,
    ) -> Awaitable[None]:
        """Make this the complete set of playlists that the user's account lists.

        Playlists that left the listing disappear for this user only. Those the
        user reached by identifier stay. Cached items do not change, but those of
        a playlist whose snapshot moved are out of date for every user.
        """
        ...

    def has_user_listing(self, connector: str, *, user_id: str) -> Awaitable[bool]:
        """Tell whether the cache holds a listing of the user's account."""
        ...


class ServiceConnectorProvider(Protocol):
    """Provider for accessing individual music service connectors.

    This protocol defines the interface for getting instances of specific
    music service connectors (Spotify, Last.fm, etc.) that can perform
    operations like getting liked tracks or loving tracks.
    """

    def get_connector(self, service_name: str) -> object:
        """Get connector instance for specified music service.

        Args:
            service_name: Name of the service (e.g., "spotify", "lastfm")

        Returns:
            Connector instance for the specified service.
            Callers narrow via capability protocols (PlaylistConnector, etc.).
        """
        ...

    def describe(self, service_name: str) -> ConnectorDescriptor:
        """Return the static registry facts for one service.

        Args:
            service_name: Name of the service (e.g., "spotify", "lastfm")

        Returns:
            Descriptor carrying display name, category, auth method, and
            declared capabilities — no user credentials are consulted.

        Raises:
            ValueError: If the service is not registered.
        """
        ...


class ConnectionProvider(Protocol):
    """Says whether a user's stored sign-in to a service works.

    Narrower than the token store: a caller gets the verdict and never a secret.
    """

    def connection(
        self, service: str, user_id: str, capability: Capability | None = None
    ) -> Awaitable[Connection]:
        """The verdict for one use, or for the sign-in as such."""
        ...

    def recent_connection(
        self, service: str, user_id: str, capability: Capability
    ) -> Awaitable[Connection]:
        """The verdict for a use that comes round every few seconds.

        It reads the database only when this process doesn't hold a working sign-in
        of the user. What the user changes in mixd counts at once, and what changes
        elsewhere within the hour.
        """
        ...
