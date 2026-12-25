"""Unit-of-work transaction + repository-provider protocol.

Split from the former monolithic ``interfaces.py``.
"""

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol, Self

from src.domain.entities.track import Track
from src.domain.matching.album_enrichment import AlbumEnrichmentProviderProtocol
from src.domain.matching.album_resolution import AlbumSource
from src.domain.matching.artist_enrichment import ArtistEnrichmentProviderProtocol
from src.domain.matching.config import MatchingConfig
from src.domain.repositories.admin import AdminRepositoryProtocol
from src.domain.repositories.album import (
    AlbumConnectorRepositoryProtocol,
    AlbumRepositoryProtocol,
)
from src.domain.repositories.album_placement import AlbumPlacementRepositoryProtocol
from src.domain.repositories.artist import (
    ArtistAliasRepositoryProtocol,
    ArtistConnectorRepositoryProtocol,
    ArtistFavoriteRepositoryProtocol,
    ArtistGroupRepositoryProtocol,
    ArtistMinterProtocol,
    ArtistRepositoryProtocol,
)
from src.domain.repositories.chat_feedback import ChatFeedbackRepositoryProtocol
from src.domain.repositories.checkpoint import CheckpointRepositoryProtocol
from src.domain.repositories.connector import (
    ConnectorGrantProvider,
    ConnectorPlaylistRepositoryProtocol,
    ConnectorRepositoryProtocol,
    ServiceConnectorProvider,
)
from src.domain.repositories.like import LikeRepositoryProtocol
from src.domain.repositories.match_review import MatchReviewRepositoryProtocol
from src.domain.repositories.metric import MetricsRepositoryProtocol
from src.domain.repositories.operation_run import OperationRunRepositoryProtocol
from src.domain.repositories.pending_action import PendingActionRepositoryProtocol
from src.domain.repositories.play import (
    ConnectorPlayRepositoryProtocol,
    PlayImportProvider,
    PlaysRepositoryProtocol,
)
from src.domain.repositories.playlist import (
    PlaylistAssignmentRepositoryProtocol,
    PlaylistLinkRepositoryProtocol,
    PlaylistRepositoryProtocol,
    PlaylistSyncBaseRepositoryProtocol,
)
from src.domain.repositories.preference import PreferenceRepositoryProtocol
from src.domain.repositories.resolution import (
    ResolutionEventRepositoryProtocol,
    ResolutionNegativeRepositoryProtocol,
    ResolutionRecorderProtocol,
)
from src.domain.repositories.schedule import ScheduleRepositoryProtocol
from src.domain.repositories.stats import StatsRepositoryProtocol
from src.domain.repositories.tag import TagRepositoryProtocol
from src.domain.repositories.track import (
    TrackIdentityServiceProtocol,
    TrackMergeServiceProtocol,
    TrackRepositoryProtocol,
)
from src.domain.repositories.user_settings import UserSettingsRepositoryProtocol
from src.domain.repositories.workflow import (
    WorkflowRepositoryProtocol,
    WorkflowRunRepositoryProtocol,
    WorkflowVersionRepositoryProtocol,
)


class UnitOfWorkProtocol(Protocol):
    """Unit of Work interface for transaction boundary management.

    This protocol follows Clean Architecture principles by allowing the application
    layer to control transaction boundaries while keeping the implementation details
    in the infrastructure layer. Each UnitOfWork instance manages a single database
    transaction and provides access to all repositories sharing that transaction.
    """

    async def __aenter__(self) -> Self:
        """Enter async context manager."""
        ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: object,
    ) -> None:
        """Exit async context manager with automatic commit/rollback."""
        ...

    async def commit(self) -> None:
        """Explicitly commit the current transaction."""
        ...

    async def rollback(self) -> None:
        """Explicitly rollback the current transaction."""
        ...

    def savepoint(self) -> AbstractAsyncContextManager[None]:
        """Nested-transaction (SAVEPOINT) scope within the current transaction.

        A failure inside the scope rolls back to the savepoint and re-raises,
        leaving the enclosing transaction usable. Required around any per-item
        write whose failure is tolerated by a continue-on-error loop: without
        it, one failed statement aborts the whole transaction and every
        subsequent statement dies with ``InFailedSqlTransaction`` (the
        v0.10.2.2 import-cascade failure).
        """
        ...

    def get_track_repository(self) -> TrackRepositoryProtocol:
        """Get track repository using this unit of work's transaction."""
        ...

    def get_playlist_repository(self) -> PlaylistRepositoryProtocol:
        """Get playlist repository using this unit of work's transaction."""
        ...

    def get_like_repository(self) -> LikeRepositoryProtocol:
        """Get like repository using this unit of work's transaction."""
        ...

    def get_artist_repository(self) -> ArtistRepositoryProtocol:
        """Get canonical artist repository using this unit of work's transaction."""
        ...

    def get_artist_connector_repository(self) -> ArtistConnectorRepositoryProtocol:
        """Get the connector-artist cache and artist mapping seam."""
        ...

    def get_artist_favorite_repository(self) -> ArtistFavoriteRepositoryProtocol:
        """Get the artist-favorites presence store."""
        ...

    def get_artist_group_repository(self) -> ArtistGroupRepositoryProtocol:
        """Get what decides which artists are shown as one."""
        ...

    def get_artist_alias_repository(self) -> ArtistAliasRepositoryProtocol:
        """Get the connector-artist alias cache."""
        ...

    def get_artist_minter(self) -> ArtistMinterProtocol:
        """Get the import-path artist minting walk over this unit of work."""
        ...

    def get_artist_enrichment_provider(self) -> ArtistEnrichmentProviderProtocol:
        """Get the source of artist aliases and external identifiers.

        A provider port, not a repository: artist enrichment asks it
        for scored statements about an artist and decides what to store.
        """
        ...

    def get_album_repository(self) -> AlbumRepositoryProtocol:
        """Get canonical album repository using this unit of work's transaction."""
        ...

    def get_album_placement_repository(self) -> AlbumPlacementRepositoryProtocol:
        """Get the repository that decides which album a stored track is on."""
        ...

    def get_album_connector_repository(self) -> AlbumConnectorRepositoryProtocol:
        """Get the connector-album cache and album mapping seam."""
        ...

    async def mint_canonicals(
        self,
        connector: str,
        payloads: Sequence[AlbumSource],
        canonicals: Mapping[str, Track],
        *,
        user_id: str,
        config: MatchingConfig,
    ) -> int:
        """Mint the artists and albums that a batch of payloads names by id.

        An import calls it after its mapping write. ``canonicals`` maps each
        payload's key to the track it resolved to. A track whose payload only
        names an album goes on the one album with that name, if there is one.
        Returns the number of tracks put on an album. A failure is logged and
        costs the import nothing, except transient contention, which raises.
        """
        ...

    def get_album_enrichment_provider(self) -> AlbumEnrichmentProviderProtocol:
        """Get the source of album identity."""
        ...

    def get_checkpoint_repository(self) -> CheckpointRepositoryProtocol:
        """Get checkpoint repository using this unit of work's transaction."""
        ...

    def get_connector_repository(self) -> ConnectorRepositoryProtocol:
        """Get connector repository using this unit of work's transaction."""
        ...

    def get_metrics_repository(self) -> MetricsRepositoryProtocol:
        """Get metrics repository using this unit of work's transaction."""
        ...

    def get_plays_repository(self) -> PlaysRepositoryProtocol:
        """Get plays repository using this unit of work's transaction."""
        ...

    def get_track_identity_service(self) -> TrackIdentityServiceProtocol:
        """Get track identity service using this unit of work's transaction."""
        ...

    def get_service_connector_provider(self) -> ServiceConnectorProvider:
        """Get service connector provider for accessing music service connectors."""
        ...

    def get_playlist_link_repository(self) -> PlaylistLinkRepositoryProtocol:
        """Get playlist link repository for managing canonical-to-external playlist mappings."""
        ...

    def get_playlist_sync_base_repository(
        self,
    ) -> PlaylistSyncBaseRepositoryProtocol:
        """Get the per-link sync base repository (last-reconciled external snapshot)."""
        ...

    def get_connector_playlist_repository(
        self,
    ) -> ConnectorPlaylistRepositoryProtocol:
        """Get connector playlist repository for playlist-related operations."""
        ...

    def get_connector_play_repository(self) -> ConnectorPlayRepositoryProtocol:
        """Get connector play repository for play ingestion and resolution operations."""
        ...

    def get_workflow_repository(self) -> WorkflowRepositoryProtocol:
        """Get workflow repository using this unit of work's transaction."""
        ...

    def get_workflow_run_repository(self) -> WorkflowRunRepositoryProtocol:
        """Get workflow run repository using this unit of work's transaction."""
        ...

    def get_workflow_version_repository(self) -> WorkflowVersionRepositoryProtocol:
        """Get workflow version repository using this unit of work's transaction."""
        ...

    def get_match_review_repository(self) -> MatchReviewRepositoryProtocol:
        """Get match review repository for review queue operations."""
        ...

    def get_preference_repository(self) -> PreferenceRepositoryProtocol:
        """Get preference repository for track preference operations."""
        ...

    def get_tag_repository(self) -> TagRepositoryProtocol:
        """Get tag repository for track tag operations."""
        ...

    def get_playlist_assignment_repository(
        self,
    ) -> PlaylistAssignmentRepositoryProtocol:
        """Get playlist assignment repository for connector-playlist → metadata bindings."""
        ...

    def get_stats_repository(self) -> StatsRepositoryProtocol:
        """Get cross-table stats repository for dashboard aggregation."""
        ...

    def get_operation_run_repository(self) -> OperationRunRepositoryProtocol:
        """Get operation_run repository for SSE-operation audit log."""
        ...

    def get_schedule_repository(self) -> ScheduleRepositoryProtocol:
        """Get schedule repository for workflow/sync calendar triggers."""
        ...

    def get_track_merge_service(self) -> TrackMergeServiceProtocol:
        """Get track merge service using this unit of work's transaction."""
        ...

    def get_chat_feedback_repository(self) -> ChatFeedbackRepositoryProtocol:
        """Get chat feedback repository for thumbs-up/down on generated workflows."""
        ...

    def get_pending_action_repository(self) -> PendingActionRepositoryProtocol:
        """Get the store for chat mutations awaiting user confirmation."""
        ...

    def get_connector_grant_provider(self) -> ConnectorGrantProvider:
        """Get the read-only view of scopes on users' stored connector grants."""
        ...

    def get_play_import_provider(self) -> PlayImportProvider:
        """Get the per-service importer/resolver lookup for play history."""
        ...

    def get_admin_repository(self) -> AdminRepositoryProtocol:
        """Get destructive whole-schema operations (``mixd admin reset``)."""
        ...

    def get_user_settings_repository(self) -> UserSettingsRepositoryProtocol:
        """Get the acting user's interface-settings blob."""
        ...

    def get_resolution_event_repository(self) -> ResolutionEventRepositoryProtocol:
        """Get the append-only identity-resolution event log."""
        ...

    def get_resolution_negative_repository(
        self,
    ) -> ResolutionNegativeRepositoryProtocol:
        """Get the negative cache (no-match backoff + sticky rejected pairs)."""
        ...

    def get_resolution_recorder(self) -> ResolutionRecorderProtocol:
        """Get the identity write seam, bound to this transaction."""
        ...
