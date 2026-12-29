"""Enriches tracks with metadata from external APIs and internal play history.

Supports two types of enrichment:
- External metadata: Fetch track details from Spotify, LastFM, MusicBrainz
- Play history: Add play counts, last played dates from database

Processes multiple tracks efficiently in batches.
"""

from typing import Literal, assert_never, cast
from uuid import UUID

from attrs import define, field

from src.application.connector_protocols import TrackMetadataConnector
from src.application.services.metrics_application_service import (
    MetricsApplicationService,
)
from src.application.services.progress_broker import ProgressBroker
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.metric_config import MetricConfigProvider
from src.application.utilities.timing import ExecutionTimer
from src.config import get_logger
from src.config.logging import logging_context
from src.domain.entities.shared import MetricValue
from src.domain.entities.track import TrackList
from src.domain.exceptions import EnrichmentFailedError
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# Type definitions for enrichment configuration
EnrichmentType = Literal[
    "external_metadata", "play_history", "preferences", "tags", "artist_favorites"
]


@define(frozen=True, slots=True)
class EnrichmentConfig:
    """Configuration for track enrichment operations.

    Specifies enrichment type (external metadata or play history) and
    required parameters for each type. Validates configuration on creation.
    """

    enrichment_type: EnrichmentType

    # External metadata enrichment options. ``connector`` is any registered
    # connector name; unknown names fail at resolve time in the registry.
    connector: str | None = None
    connector_instance: TrackMetadataConnector | None = None
    track_metric_names: list[str] = field(factory=list)

    # Play history enrichment options
    metrics: list[str] = field(factory=lambda: ["total_plays", "last_played_dates"])
    period_days: int | None = None

    def __attrs_post_init__(self) -> None:
        """Validate enrichment configuration."""
        if self.enrichment_type == "external_metadata":
            if not self.connector:
                raise ValueError(
                    "Connector must be specified for external metadata enrichment"
                )
            if not self.connector_instance:
                raise ValueError(
                    "Connector instance must be provided for external metadata enrichment"
                )
            if not self.track_metric_names:
                raise ValueError(
                    "Track metric names must be specified for external metadata enrichment"
                )
        elif self.enrichment_type == "play_history" and not self.metrics:
            raise ValueError("Metrics must be specified for play history enrichment")


@define(frozen=True, slots=True)
class EnrichTracksCommand:
    """Command for track enrichment operations.

    Contains tracks to enrich and configuration specifying the enrichment
    type and parameters. Allows empty tracklists.
    """

    user_id: str
    tracklist: TrackList
    enrichment_config: EnrichmentConfig
    progress_broker: ProgressBroker | None = None
    parent_operation_id: str | None = None


@define(frozen=True, slots=True)
class EnrichTracksResult:
    """Result of track enrichment operation.

    Contains enriched tracks with added metadata, operation statistics
    (counts, timing), and any errors encountered during processing.
    """

    enriched_tracklist: TrackList
    metrics_added: dict[str, dict[UUID, MetricValue]]
    track_count: int
    enriched_count: int
    execution_time_ms: int = 0
    errors: list[str] = field(factory=list)


@define(slots=True)
class EnrichTracksUseCase:
    """Enriches tracks with metadata from external APIs or internal play data.

    Supports two enrichment types:
    - External metadata: Fetches track details from Spotify, LastFM, MusicBrainz
    - Play history: Adds play counts and timestamps from database

    Processes multiple tracks in batches for efficiency. Filters out tracks
    without database IDs as they cannot be enriched. Returns detailed results
    including operation statistics and any errors.

    Used by workflow enrichment nodes and play history workflows.
    """

    metric_config: MetricConfigProvider
    metrics_service: MetricsApplicationService = field(init=False)

    def __attrs_post_init__(self) -> None:
        self.metrics_service = MetricsApplicationService(
            metric_config=self.metric_config
        )

    async def execute(
        self, command: EnrichTracksCommand, uow: UnitOfWorkProtocol
    ) -> EnrichTracksResult:
        """Enriches tracks with metadata based on configuration.

        Filters tracks to those with database IDs, then delegates to either
        external metadata or play history enrichment based on config type.
        Returns detailed results including operation statistics.

        Args:
            command: Enrichment command with tracks and configuration.
            uow: Unit of work for repository and service access.

        Returns:
            Result with enriched tracks, metrics added, and operation stats.
        """
        timer = ExecutionTimer()

        async with uow:
            with logging_context(
                operation="enrich_tracks_use_case",
                enrichment_type=command.enrichment_config.enrichment_type,
                track_count=len(command.tracklist.tracks),
            ):
                logger.info(
                    f"Starting {command.enrichment_config.enrichment_type} enrichment "
                    f"for {len(command.tracklist.tracks)} tracks"
                )

                if not command.tracklist.tracks:
                    logger.info("Empty tracklist — nothing to enrich")
                    return EnrichTracksResult(
                        enriched_tracklist=command.tracklist,
                        metrics_added={},
                        track_count=0,
                        enriched_count=0,
                        execution_time_ms=timer.stop(),
                    )

                try:
                    return await self._run_enrichment_strategy(command, uow, timer)

                except EnrichmentFailedError:
                    raise
                except Exception as e:
                    # Don't swallow into a success-shaped result: a total
                    # enrichment failure must surface so the executor degrades
                    # (run completes visibly degraded) rather than letting a
                    # downstream filter silently drop every track. The CLI and
                    # web both render the resulting FAILED/degraded run.
                    logger.error(f"Track enrichment failed: {e}")
                    raise EnrichmentFailedError(
                        command.enrichment_config.enrichment_type, str(e)
                    ) from e

    async def _run_enrichment_strategy(
        self,
        command: EnrichTracksCommand,
        uow: UnitOfWorkProtocol,
        timer: ExecutionTimer,
    ) -> EnrichTracksResult:
        """Delegates to the appropriate enrichment strategy and builds the result.

        Extracted from ``execute`` so the protective ``try`` clause stays small;
        the same statements remain guarded by the caller's broad ``except``.
        """

        # Delegate to the strategy for the configured enrichment type.
        match command.enrichment_config.enrichment_type:
            case "external_metadata":
                result = await self._enrich_external_metadata(
                    command.tracklist,
                    command.enrichment_config,
                    uow,
                    user_id=command.user_id,
                    progress_broker=command.progress_broker,
                    parent_operation_id=command.parent_operation_id,
                )
            case "play_history":
                result = await self._enrich_play_history(
                    command.tracklist,
                    command.enrichment_config,
                    uow,
                    user_id=command.user_id,
                )
            case "preferences":
                result = await self._enrich_preferences(
                    command.tracklist,
                    uow,
                    user_id=command.user_id,
                )
            case "tags":
                result = await self._enrich_tags(
                    command.tracklist,
                    uow,
                    user_id=command.user_id,
                )
            case "artist_favorites":
                result = await self._enrich_artist_favorites(
                    command.tracklist,
                    uow,
                    user_id=command.user_id,
                )
            case _:
                assert_never(command.enrichment_config.enrichment_type)

        enriched_count = sum(len(metrics) for metrics in result[1].values())

        logger.info(
            f"Successfully enriched tracks with {enriched_count} total metric values"
        )

        return EnrichTracksResult(
            enriched_tracklist=result[0],
            metrics_added=result[1],
            track_count=len(command.tracklist.tracks),
            enriched_count=enriched_count,
            execution_time_ms=timer.stop(),
            errors=[],
        )

    async def _enrich_external_metadata(
        self,
        tracklist: TrackList,
        config: EnrichmentConfig,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
        progress_broker: ProgressBroker | None = None,
        parent_operation_id: str | None = None,
    ) -> tuple[TrackList, dict[str, dict[UUID, MetricValue]]]:
        """Enriches tracks with metadata from external APIs.

        Fetches track metrics from Spotify, Last.fm, or MusicBrainz using cache-first
        strategy with registered metric configurations. Requires tracks to have database IDs.

        Args:
            tracklist: Tracks to enrich (must have database IDs).
            config: External metadata configuration with connector and extractors.
            uow: Unit of work for database transaction management.

        Returns:
            Tuple of (enriched_tracklist, metrics_dictionary).
        """
        logger.info(f"Enriching with {config.connector} metadata")

        # Narrowing only: EnrichmentConfig.__attrs_post_init__ already enforces
        # both fields for external_metadata configs.
        connector, connector_instance = config.connector, config.connector_instance
        if connector is None or connector_instance is None:
            raise ValueError(
                "external_metadata enrichment requires connector and connector_instance"
            )

        # Get track metric names directly from configuration
        metric_names = config.track_metric_names

        if not metric_names:
            logger.warning("No metrics specified for enrichment")
            return tracklist, {}

        track_ids = [t.id for t in tracklist.tracks]

        logger.info(
            f"Fetching {len(metric_names)} metrics for {len(track_ids)} tracks from {connector}"
        )

        # Step 1: Ensure tracks have connector mappings for metric collection
        await self._ensure_track_identities(
            tracklist=tracklist,
            connector=connector,
            connector_instance=connector_instance,
            uow=uow,
            user_id=user_id,
            progress_broker=progress_broker,
            parent_operation_id=parent_operation_id,
        )

        # Step 2: Use MetricsApplicationService for cache-first metric resolution
        metrics, fresh_ids = await self.metrics_service.get_external_track_metrics(
            track_ids=track_ids,
            connector=connector,
            metric_names=metric_names,
            uow=uow,
            user_id=user_id,
            connector_instance=connector_instance,
            progress_broker=progress_broker,
            parent_operation_id=parent_operation_id,
        )

        # Merge metrics with any existing ones (don't overwrite previous enrichers)
        current_metrics = tracklist.metadata.get("metrics", {})
        merged_metrics = {**current_metrics, **metrics}
        current_fresh = tracklist.metadata.get("fresh_metric_ids", {})
        merged_fresh = {**current_fresh, **{k: list(v) for k, v in fresh_ids.items()}}
        enriched_tracklist = tracklist.with_metadata(
            "metrics", merged_metrics
        ).with_metadata("fresh_metric_ids", merged_fresh)

        logger.info(
            f"Successfully enriched tracklist with {len(metrics)} metric types and "
            f"{sum(len(values) for values in metrics.values())} total values "
            f"({sum(len(ids) for ids in fresh_ids.values())} fresh)"
        )

        return enriched_tracklist, metrics

    async def _enrich_play_history(
        self,
        tracklist: TrackList,
        config: EnrichmentConfig,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
    ) -> tuple[TrackList, dict[str, dict[UUID, MetricValue]]]:
        """Enriches tracks with play history data from database.

        Adds play counts, last played dates, and optionally period-specific
        play counts. Calculates date ranges if period_days is specified.

        Args:
            tracklist: Tracks to enrich (must have database IDs).
            config: Play history configuration with metrics and optional period.
            uow: Unit of work for accessing plays repository.

        Returns:
            Tuple of (enriched_tracklist, metrics_dictionary).
        """
        from datetime import UTC, datetime, timedelta

        logger.info(f"Enriching with play history metrics: {config.metrics}")

        if not tracklist.tracks:
            logger.info("No tracks to enrich")
            return tracklist, {}

        track_ids = [t.id for t in tracklist.tracks]

        # Calculate period boundaries if needed
        period_start, period_end = None, None
        if "period_plays" in config.metrics and config.period_days:
            period_end = datetime.now(UTC)
            period_start = period_end - timedelta(days=config.period_days)

        # Get plays repository from UnitOfWork
        play_repo = uow.get_plays_repository()

        play_metrics = await play_repo.get_play_aggregations(
            track_ids=track_ids,
            metrics=config.metrics,
            user_id=user_id,
            period_start=period_start,
            period_end=period_end,
        )

        if not play_metrics:
            logger.info("No play data found for tracks")
            return tracklist, {}

        # Merge with existing metrics. PlayAggregationResult is a TypedDict with
        # heterogeneous value types (dict[UUID, int], dict[UUID, datetime | None]) —
        # all subtypes of MetricValue, but dict invariance forces an explicit widening.
        widened_play_metrics = cast(
            dict[str, dict[UUID, MetricValue]], dict(play_metrics)
        )
        current_metrics = tracklist.metadata.get("metrics", {})
        combined_metrics: dict[str, dict[UUID, MetricValue]] = {
            **current_metrics,
            **widened_play_metrics,
        }

        logger.info(f"Enriched with {len(play_metrics)} play metric types")
        enriched_tracklist = tracklist.with_metadata("metrics", combined_metrics)

        return enriched_tracklist, widened_play_metrics

    async def _enrich_preferences(
        self,
        tracklist: TrackList,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
    ) -> tuple[TrackList, dict[str, dict[UUID, MetricValue]]]:
        """Enriches tracks with user preferences (star/yah/hmm/skip/nah).

        Batch-loads preferences for every track onto tracklist.metadata["preferences"]
        so downstream filter.by_preference and sorter.by_preference nodes can operate
        on the data. Unrated tracks are absent from the dict.

        Returns an empty metrics dict — preferences don't fit the scalar MetricValue
        shape and live at a dedicated metadata key.
        """
        track_ids = [t.id for t in tracklist.tracks]

        preference_repo = uow.get_preference_repository()
        preferences = await preference_repo.get_preferences(track_ids, user_id=user_id)

        logger.info(
            f"Loaded preferences for {len(preferences)}/{len(track_ids)} tracks"
        )
        enriched_tracklist = tracklist.with_metadata("preferences", preferences)

        return enriched_tracklist, {}

    async def _enrich_tags(
        self,
        tracklist: TrackList,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
    ) -> tuple[TrackList, dict[str, dict[UUID, MetricValue]]]:
        """Enriches tracks with user tags.

        Batch-loads tags for every track onto tracklist.metadata["tags"] so
        downstream filter.by_tag / filter.by_tag_namespace nodes can operate on
        the data. Tracks with no tags are absent from the dict.

        Returns an empty metrics dict — tag lists don't fit the scalar MetricValue
        shape and live at a dedicated metadata key.
        """
        track_ids = [t.id for t in tracklist.tracks]

        tag_repo = uow.get_tag_repository()
        tags = await tag_repo.get_tags(track_ids, user_id=user_id)

        logger.info(f"Loaded tags for {len(tags)}/{len(track_ids)} tracks")
        enriched_tracklist = tracklist.with_metadata("tags", tags)

        return enriched_tracklist, {}

    async def _enrich_artist_favorites(
        self,
        tracklist: TrackList,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
    ) -> tuple[TrackList, dict[str, dict[UUID, MetricValue]]]:
        """Enriches the tracklist with the listener's favorited artist ids.

        Writes the full favorite-artist-id set onto
        ``tracklist.metadata["favorite_artist_ids"]`` so downstream
        ``filter.by_artist_ids`` nodes configured with ``favorites_only`` can
        match against it. This is a tracklist-level flag, not per-track, so
        it has no per-track metric to report.

        Returns an empty metrics dict — the favorite set isn't a scalar
        MetricValue and lives at a dedicated metadata key.
        """
        favorite_repo = uow.get_artist_favorite_repository()
        favorite_artist_ids = await favorite_repo.get_favorite_artist_ids(
            user_id=user_id
        )

        logger.info(f"Loaded {len(favorite_artist_ids)} favorite artist ids")
        enriched_tracklist = tracklist.with_metadata(
            "favorite_artist_ids", favorite_artist_ids
        )

        return enriched_tracklist, {}

    async def _ensure_track_identities(
        self,
        tracklist: TrackList,
        connector: str,
        connector_instance: TrackMetadataConnector,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
        progress_broker: ProgressBroker | None = None,
        parent_operation_id: str | None = None,
    ) -> None:
        """Ensure tracks have connector mappings by coordinating with the identity resolution system.

        This method serves as a coordinator between enrichment and identity resolution,
        delegating the actual matching work to the existing MatchAndIdentifyTracksUseCase.

        Args:
            tracklist: Tracks that may need identity mappings.
            connector: External service name (e.g., "lastfm").
            connector_instance: Connector instance for API calls.
            uow: Unit of work for database access.
            progress_broker: Optional progress manager for sub-operation tracking.
            parent_operation_id: Parent operation ID for sub-operation nesting.
        """
        logger.info(
            f"Ensuring track identities for {len(tracklist.tracks)} tracks with {connector}",
            connector=connector,
            track_count=len(tracklist.tracks),
        )

        try:
            await self._resolve_track_identities(
                tracklist,
                connector,
                connector_instance,
                uow,
                user_id=user_id,
                progress_broker=progress_broker,
                parent_operation_id=parent_operation_id,
            )

        except Exception as e:
            logger.warning(
                f"Failed to ensure track identities for {connector}: {e}",
                connector=connector,
                error=str(e),
            )
            # Don't raise - metrics collection can proceed with existing mappings

        # The metrics can fail, and what was found here is good without them.
        await commit_batch(uow)

    async def _resolve_track_identities(
        self,
        tracklist: TrackList,
        connector: str,
        connector_instance: TrackMetadataConnector,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
        progress_broker: ProgressBroker | None = None,
        parent_operation_id: str | None = None,
    ) -> None:
        """Run identity resolution via ``MatchAndIdentifyTracksUseCase``.

        Extracted from ``_ensure_track_identities`` so the protective ``try``
        clause stays small; the caller's broad ``except`` still guards this work.
        """
        from src.application.use_cases.match_and_identify_tracks import (
            MatchAndIdentifyTracksCommand,
            MatchAndIdentifyTracksUseCase,
        )

        # Use the existing identity resolution system
        match_command = MatchAndIdentifyTracksCommand(
            user_id=user_id,
            tracklist=tracklist,
            connector=connector,
            connector_instance=connector_instance,
            progress_broker=progress_broker,
            parent_operation_id=parent_operation_id,
        )

        match_use_case = MatchAndIdentifyTracksUseCase()
        match_result = await match_use_case.execute(match_command, uow)

        logger.info(
            f"Identity resolution completed: {match_result.resolved_count}/{match_result.track_count} tracks have {connector} mappings",
            connector=connector,
            resolved_count=match_result.resolved_count,
            total_tracks=match_result.track_count,
        )

        if match_result.errors:
            logger.warning(
                f"Identity resolution encountered {len(match_result.errors)} errors for {connector}"
            )
