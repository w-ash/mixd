"""Database Unit of Work implementation for transaction boundary management.

This module provides the concrete implementation of the UnitOfWork pattern,
handling transaction management and repository creation using a shared database session.
"""

# Legitimate Any: SQLAlchemy column types, JSON fields

from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Final, Self

from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities.connector import ConnectorDescriptor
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
from src.infrastructure.connectors.musicbrainz.album_enrichment import (
    MusicBrainzAlbumEnrichmentProvider,
)
from src.infrastructure.connectors.musicbrainz.artist_enrichment import (
    MusicBrainzArtistEnrichmentProvider,
)
from src.infrastructure.connectors.musicbrainz.client import MusicBrainzAPIClient
from src.infrastructure.persistence.artist_minting import artist_minter
from src.infrastructure.persistence.minting import mint_canonicals
from src.infrastructure.persistence.repositories.album.connector import (
    AlbumConnectorRepository,
)
from src.infrastructure.persistence.repositories.album.core import AlbumRepository
from src.infrastructure.persistence.repositories.album.placement import (
    AlbumPlacementRepository,
)
from src.infrastructure.persistence.repositories.artist.aliases import (
    ArtistAliasRepository,
)
from src.infrastructure.persistence.repositories.artist.connector import (
    ArtistConnectorRepository,
)
from src.infrastructure.persistence.repositories.artist.core import ArtistRepository
from src.infrastructure.persistence.repositories.artist.favorites import (
    ArtistFavoriteRepository,
)
from src.infrastructure.persistence.repositories.artist.groups import (
    ArtistGroupRepository,
)
from src.infrastructure.persistence.repositories.play.connector import (
    ConnectorTrackPlayRepository,
)
from src.infrastructure.persistence.repositories.playlist.connector import (
    ConnectorPlaylistRepository,
)
from src.infrastructure.persistence.repositories.playlist.core import PlaylistRepository
from src.infrastructure.persistence.repositories.resolution import (
    ResolutionEventRepository,
    ResolutionNegativeRepository,
)
from src.infrastructure.persistence.repositories.sync import SyncCheckpointRepository
from src.infrastructure.persistence.repositories.track.connector import (
    TrackConnectorRepository,
)
from src.infrastructure.persistence.repositories.track.core import TrackRepository
from src.infrastructure.persistence.repositories.track.likes import TrackLikeRepository
from src.infrastructure.persistence.repositories.track.metrics import (
    TrackMetricsRepository,
)
from src.infrastructure.persistence.repositories.track.plays import TrackPlayRepository
from src.infrastructure.services.resolution_recorder import ResolutionRecorder
from src.infrastructure.services.track_identity_service_impl import (
    TrackIdentityServiceImpl,
)

# Cache slot for the MusicBrainz client the enrichment providers wrap.
# It lives beside the connectors so ``__aexit__`` closes it: a per-call client
# would restart the 1 req/s pacing window on every entity.
_MUSICBRAINZ_CLIENT_KEY: Final = "musicbrainz_client"


class DatabaseUnitOfWork:
    """Database implementation of the Unit of Work pattern.

    This class manages database transactions and provides access to all repositories
    that share the same transaction context. It follows Clean Architecture principles
    by implementing the domain's UnitOfWorkProtocol interface.

    The unit of work automatically commits on successful exit or rollback on exceptions,
    but also allows explicit commit/rollback control for complex business logic.
    """

    _session: AsyncSession
    _committed: bool
    _connector_cache: dict[str, object]
    _resolution_events: ResolutionEventRepositoryProtocol | None
    _resolution_negatives: ResolutionNegativeRepositoryProtocol | None
    _resolution_recorder: ResolutionRecorderProtocol | None

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with database session.

        Args:
            session: SQLAlchemy async session for database operations
        """
        self._session = session
        self._committed = False
        self._connector_cache = {}
        self._resolution_events = None
        self._resolution_negatives = None
        self._resolution_recorder = None

    async def __aenter__(self) -> Self:
        """Enter async context manager."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: object,
    ) -> None:
        """Exit async context manager with automatic commit/rollback.

        If an exception occurred, automatically rollback the transaction.
        If no exception occurred and commit wasn't called explicitly, commit the transaction.
        """
        if exc_type is not None:
            await self.rollback()
        elif not self._committed:
            await self.commit()
        # Close cached connector instances
        from src.application.connector_protocols import Closeable

        for connector in self._connector_cache.values():
            if isinstance(connector, Closeable):
                await connector.aclose()
        self._connector_cache.clear()

    async def commit(self) -> None:
        """Explicitly commit the current transaction."""
        await self._session.commit()
        self._committed = True

    async def commit_batch(self) -> None:
        """Commit the current batch without marking the UoW as fully committed.

        Issues a real PostgreSQL COMMIT (not a flush), making all pending writes
        durable. SQLAlchemy's autobegin starts a new implicit transaction
        immediately after.

        Unlike ``commit()``, this does NOT set ``_committed = True``, so the
        ``__aexit__`` auto-commit safety net remains active for the final
        transaction on clean exit.

        Callers MUST use idempotent writes (upserts via ON CONFLICT) because
        rollback cannot undo already-committed batches. Depends on the session's
        ``expire_on_commit=False`` setting to prevent ``DetachedInstanceError``
        on ORM objects held across commit boundaries.
        """
        await self._session.commit()

    async def rollback(self) -> None:
        """Explicitly rollback the current transaction."""
        await self._session.rollback()

    @asynccontextmanager
    async def savepoint(self) -> AsyncGenerator[None]:
        """SAVEPOINT scope: a failure inside rolls back to it and re-raises.

        The enclosing transaction stays usable, which is what makes
        continue-on-error item loops safe. The RLS ``after_begin`` hook skips
        savepoints (``transaction.parent is not None``), so ``app.user_id``
        set on the top-level transaction is unaffected.
        """
        async with self._session.begin_nested():
            yield

    def get_track_repository(self) -> TrackRepositoryProtocol:
        """Get track repository using this unit of work's transaction."""
        return TrackRepository(self._session)

    def get_playlist_repository(self) -> PlaylistRepositoryProtocol:
        """Get playlist repository using this unit of work's transaction."""
        return PlaylistRepository(self._session)

    def get_like_repository(self) -> LikeRepositoryProtocol:
        """Get like repository using this unit of work's transaction."""
        return TrackLikeRepository(self._session)

    def get_artist_repository(self) -> ArtistRepositoryProtocol:
        """Get canonical artist repository using this unit of work's transaction."""
        return ArtistRepository(self._session)

    def get_artist_connector_repository(self) -> ArtistConnectorRepositoryProtocol:
        """Get the connector-artist cache and artist mapping seam."""
        return ArtistConnectorRepository(self._session)

    def get_artist_favorite_repository(self) -> ArtistFavoriteRepositoryProtocol:
        """Get the artist-favorites presence store."""
        return ArtistFavoriteRepository(self._session)

    def get_artist_group_repository(self) -> ArtistGroupRepositoryProtocol:
        """Get what decides which artists are shown as one."""
        return ArtistGroupRepository(self._session)

    def get_artist_alias_repository(self) -> ArtistAliasRepositoryProtocol:
        """Get the connector-artist alias cache."""
        return ArtistAliasRepository(self._session)

    def get_artist_minter(self) -> ArtistMinterProtocol:
        """Get the import-path artist minting walk over this unit of work."""
        return artist_minter(self)

    def get_album_repository(self) -> AlbumRepositoryProtocol:
        """Get canonical album repository using this unit of work's transaction."""
        return AlbumRepository(self._session)

    def get_album_placement_repository(self) -> AlbumPlacementRepositoryProtocol:
        """Get the repository that decides which album a stored track is on."""
        return AlbumPlacementRepository(self._session)

    def get_album_connector_repository(self) -> AlbumConnectorRepositoryProtocol:
        """Get the connector-album cache and album mapping seam."""
        return AlbumConnectorRepository(self._session)

    async def mint_canonicals(
        self,
        connector: str,
        payloads: Sequence[AlbumSource],
        canonicals: Mapping[str, Track],
        *,
        user_id: str,
        config: MatchingConfig,
    ) -> int:
        """Mint the artists and albums that a batch of payloads names by id."""
        return await mint_canonicals(
            self, connector, payloads, canonicals, user_id=user_id, config=config
        )

    def get_checkpoint_repository(self) -> CheckpointRepositoryProtocol:
        """Get checkpoint repository using this unit of work's transaction."""
        return SyncCheckpointRepository(self._session)

    def get_connector_repository(self) -> ConnectorRepositoryProtocol:
        """Get connector repository using this unit of work's transaction."""
        return TrackConnectorRepository(self._session)

    def get_playlist_link_repository(self) -> PlaylistLinkRepositoryProtocol:
        """Get playlist link repository for managing canonical-to-external playlist mappings."""
        from src.infrastructure.persistence.repositories.playlist.links import (
            PlaylistLinkRepository,
        )

        return PlaylistLinkRepository(self._session)

    def get_playlist_sync_base_repository(
        self,
    ) -> PlaylistSyncBaseRepositoryProtocol:
        """Get the per-link sync base repository (last-reconciled external snapshot)."""
        from src.infrastructure.persistence.repositories.playlist.sync_base import (
            PlaylistSyncBaseRepository,
        )

        return PlaylistSyncBaseRepository(self._session)

    def get_connector_playlist_repository(self) -> ConnectorPlaylistRepositoryProtocol:
        """Get connector playlist repository using this unit of work's transaction."""
        return ConnectorPlaylistRepository(self._session)

    def get_connector_play_repository(self) -> ConnectorPlayRepositoryProtocol:
        """Get connector play repository using this unit of work's transaction."""
        return ConnectorTrackPlayRepository(self._session)

    def get_metrics_repository(self) -> MetricsRepositoryProtocol:
        """Get metrics repository using this unit of work's transaction."""
        return TrackMetricsRepository(self._session)

    def get_plays_repository(self) -> PlaysRepositoryProtocol:
        """Get plays repository using this unit of work's transaction."""
        return TrackPlayRepository(self._session)

    def get_track_identity_service(self) -> TrackIdentityServiceProtocol:
        """Get track identity service using this unit of work's transaction."""
        # Create repositories for the service to use
        track_repo = self.get_track_repository()
        connector_repo = self.get_connector_repository()
        return TrackIdentityServiceImpl(
            track_repo, connector_repo, self.get_resolution_recorder()
        )

    def get_service_connector_provider(self) -> ServiceConnectorProvider:
        """Get service connector provider with per-UoW instance caching."""
        from src.infrastructure.connectors import discover_connectors

        cache = self._connector_cache

        class CachingConnectorProvider:
            """Connector provider that caches instances for the UoW's lifetime."""

            def get_connector(self, service_name: str) -> object:
                if service_name in cache:
                    return cache[service_name]
                connectors = discover_connectors()
                if service_name not in connectors:
                    raise ValueError(f"Unknown connector: {service_name}")
                instance = connectors[service_name]["factory"]()
                cache[service_name] = instance
                return instance

            def describe(self, service_name: str) -> ConnectorDescriptor:
                connectors = discover_connectors()
                config = connectors.get(service_name)
                if config is None:
                    raise ValueError(f"Unknown connector: {service_name}")
                return ConnectorDescriptor(
                    name=service_name,
                    display_name=config["display_name"],
                    category=config["category"],
                    auth_method=config["auth_method"],
                    capabilities=config["capabilities"],
                )

        return CachingConnectorProvider()

    def get_workflow_repository(self) -> WorkflowRepositoryProtocol:
        """Get workflow repository using this unit of work's transaction."""
        from src.infrastructure.persistence.repositories.workflow.core import (
            WorkflowRepository,
        )

        return WorkflowRepository(self._session)

    def get_workflow_run_repository(self) -> WorkflowRunRepositoryProtocol:
        """Get workflow run repository using this unit of work's transaction."""
        from src.infrastructure.persistence.repositories.workflow.runs import (
            WorkflowRunRepository,
        )

        return WorkflowRunRepository(self._session)

    def get_workflow_version_repository(self) -> WorkflowVersionRepositoryProtocol:
        """Get workflow version repository using this unit of work's transaction."""
        from src.infrastructure.persistence.repositories.workflow.versions import (
            WorkflowVersionRepository,
        )

        return WorkflowVersionRepository(self._session)

    def get_match_review_repository(self) -> MatchReviewRepositoryProtocol:
        """Get match review repository for review queue operations."""
        from src.infrastructure.persistence.repositories.match_review import (
            MatchReviewRepository,
        )

        return MatchReviewRepository(self._session)

    def get_preference_repository(self) -> PreferenceRepositoryProtocol:
        """Get preference repository for track preference operations."""
        from src.infrastructure.persistence.repositories.track.preferences import (
            TrackPreferenceRepository,
        )

        return TrackPreferenceRepository(self._session)

    def get_tag_repository(self) -> TagRepositoryProtocol:
        """Get tag repository for track tag operations."""
        from src.infrastructure.persistence.repositories.track.tags import (
            TrackTagRepository,
        )

        return TrackTagRepository(self._session)

    def get_playlist_assignment_repository(
        self,
    ) -> PlaylistAssignmentRepositoryProtocol:
        """Get playlist assignment repository."""
        from src.infrastructure.persistence.repositories.playlist.assignment import (
            PlaylistAssignmentRepository,
        )

        return PlaylistAssignmentRepository(self._session)

    def get_stats_repository(self) -> StatsRepositoryProtocol:
        """Get cross-table stats repository for dashboard aggregation."""
        from src.infrastructure.persistence.repositories.stats import StatsRepository

        return StatsRepository(self._session)

    def get_operation_run_repository(self) -> OperationRunRepositoryProtocol:
        """Get operation_run repository for SSE-operation audit log."""
        from src.infrastructure.persistence.repositories.operation_run import (
            OperationRunRepository,
        )

        return OperationRunRepository(self._session)

    def get_schedule_repository(self) -> ScheduleRepositoryProtocol:
        """Get schedule repository for workflow/sync calendar triggers."""
        from src.infrastructure.persistence.repositories.schedule import (
            ScheduleRepository,
        )

        return ScheduleRepository(self._session)

    def get_track_merge_service(self) -> TrackMergeServiceProtocol:
        """Get track merge service using this unit of work's transaction."""
        from src.infrastructure.services.track_merge_service import TrackMergeService

        return TrackMergeService()

    def get_chat_feedback_repository(self) -> ChatFeedbackRepositoryProtocol:
        """Get chat feedback repository for thumbs-up/down on generated workflows."""
        from src.infrastructure.persistence.repositories.chat_feedback import (
            ChatFeedbackRepository,
        )

        return ChatFeedbackRepository(self._session)

    def get_pending_action_repository(self) -> PendingActionRepositoryProtocol:
        """Get the store for chat mutations awaiting user confirmation."""
        from src.infrastructure.persistence.repositories.pending_actions import (
            PendingActionRepository,
        )

        return PendingActionRepository(self._session)

    def get_connector_grant_provider(self) -> ConnectorGrantProvider:
        """Get the read-only view of scopes on users' stored connector grants."""
        from src.infrastructure.connectors._shared.token_storage import (
            TokenStorageGrantProvider,
            get_token_storage,
        )

        return TokenStorageGrantProvider(get_token_storage())

    def _musicbrainz_client(self) -> MusicBrainzAPIClient:
        """The one MusicBrainz client of this unit of work.

        Cached, and closed by ``__aexit__`` with the connectors: it owns an
        httpx2 pool and the 1 req/s pacing window, both of which have to
        survive a whole batch rather than be rebuilt per question.
        """
        client = self._connector_cache.get(_MUSICBRAINZ_CLIENT_KEY)
        if not isinstance(client, MusicBrainzAPIClient):
            client = MusicBrainzAPIClient()
            self._connector_cache[_MUSICBRAINZ_CLIENT_KEY] = client
        return client

    def get_artist_enrichment_provider(self) -> ArtistEnrichmentProviderProtocol:
        """Get MusicBrainz as the source of artist aliases and external ids."""
        return MusicBrainzArtistEnrichmentProvider(client=self._musicbrainz_client())

    def get_album_enrichment_provider(self) -> AlbumEnrichmentProviderProtocol:
        """Get MusicBrainz as the source of album identity."""
        return MusicBrainzAlbumEnrichmentProvider(client=self._musicbrainz_client())

    def get_play_import_provider(self) -> PlayImportProvider:
        """Get the per-service importer/resolver lookup for play history."""
        from src.infrastructure.services.play_import_registry import (
            get_play_import_registry,
        )

        return get_play_import_registry()

    def get_admin_repository(self) -> AdminRepositoryProtocol:
        """Get destructive whole-schema operations (``mixd admin reset``)."""
        from src.infrastructure.persistence.repositories.admin import AdminRepository

        return AdminRepository(self._session)

    def get_user_settings_repository(self) -> UserSettingsRepositoryProtocol:
        """Get the acting user's interface-settings blob."""
        from src.infrastructure.persistence.repositories.user_settings import (
            UserSettingsRepository,
        )

        return UserSettingsRepository(self._session)

    def get_resolution_event_repository(self) -> ResolutionEventRepositoryProtocol:
        """Get the append-only identity-resolution event log."""
        if self._resolution_events is None:
            self._resolution_events = ResolutionEventRepository(self._session)
        return self._resolution_events

    def get_resolution_negative_repository(
        self,
    ) -> ResolutionNegativeRepositoryProtocol:
        """Get the negative cache (no-match backoff + sticky rejected pairs)."""
        if self._resolution_negatives is None:
            self._resolution_negatives = ResolutionNegativeRepository(self._session)
        return self._resolution_negatives

    def get_resolution_recorder(self) -> ResolutionRecorderProtocol:
        """Get the identity write seam, bound to this transaction.

        Memoized: ``ResolutionRecorder.__init__`` recomputes the matcher
        version on every construction — a sha256 over the probabilistic config
        plus a fresh settings read — and the use cases build two or three
        recorders per execution. The recorder's own docstring already promised
        that every accessor resolves to the same objects on the same
        transaction; caching here is what makes that true rather than
        aspirational.
        """
        if self._resolution_recorder is None:
            self._resolution_recorder = ResolutionRecorder(
                self._session,
                events=self.get_resolution_event_repository(),
                negatives=self.get_resolution_negative_repository(),
            )
        return self._resolution_recorder
