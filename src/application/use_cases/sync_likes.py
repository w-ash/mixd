"""Synchronizes liked tracks between a connector and the local library.

Imports liked tracks from any connector declaring ``likes_import`` and exports
locally liked tracks to any connector declaring ``likes_export``. Both sides are
connector-agnostic: the service name arrives on the command, and every display
string is derived from the registry descriptor. Supports incremental syncing
with checkpoints to resume interrupted operations.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from attrs import Factory, define

from src.application.connector_protocols import LoveTrackConnector
from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.after_import import complete_after_import
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_resolver import (
    resolve_liked_track_connector,
    resolve_love_track_connector,
)
from src.application.utilities.batch_results import BatchItemResult, BatchItemStatus
from src.config import get_logger, settings
from src.config.constants import BusinessLimits
from src.domain.entities import (
    ConnectorTrack,
    OperationResult,
    SyncCheckpoint,
    Track,
)
from src.domain.entities.operations import UNSET, Unset
from src.domain.entities.progress import ProgressEmitter
from src.domain.exceptions import ConnectorActionRequiredError
from src.domain.repositories.errors import is_transient_contention
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# Rewind applied to the export watermark. Absorbs clock skew between the app
# and database ``updated_at`` values.
_CHECKPOINT_LOOKBACK = timedelta(seconds=60)


# -------------------------------------------------------------------------
# SHARED CHECKPOINT & LIKE HELPERS
# -------------------------------------------------------------------------


async def update_checkpoint(
    checkpoint: SyncCheckpoint,
    uow: UnitOfWorkProtocol,
    timestamp: datetime | None = None,
    cursor: str | Unset | None = UNSET,
    remote_total: int | Unset | None = UNSET,
) -> SyncCheckpoint:
    """Update checkpoint with new timestamp/cursor/remote_total."""
    updated = checkpoint.with_update(
        timestamp=timestamp or datetime.now(UTC),
        cursor=cursor,
        remote_total=remote_total,
    )
    checkpoint_repo = uow.get_checkpoint_repository()
    return await checkpoint_repo.save_sync_checkpoint(updated)


def _display_name(connector: str, uow: UnitOfWorkProtocol) -> str:
    """Registry display name for a connector ("spotify" → "Spotify").

    Every user-visible string in this module is built from it, so an added
    connector needs no new literals here.
    """
    return uow.get_service_connector_provider().describe(connector).display_name


# -------------------------------------------------------------------------
# COMMAND CLASSES
# -------------------------------------------------------------------------


@define(frozen=True, slots=True)
class ImportLikesCommand:
    """Parameters for importing a connector's liked tracks."""

    user_id: str
    connector: str
    limit: int | None = None
    max_imports: int | None = None
    force: bool = False


@define(frozen=True, slots=True)
class ExportLovesCommand:
    """Parameters for exporting locally liked tracks as loves."""

    user_id: str
    connector: str
    batch_size: int | None = None
    max_exports: int | None = None
    override_date: datetime | None = None


# -------------------------------------------------------------------------
# USE CASES
# -------------------------------------------------------------------------


@define(slots=True)
class ImportLikesUseCase:
    """Imports a connector's liked tracks into the local database."""

    resolution: TrackResolutionService = Factory(TrackResolutionService)

    async def execute(
        self,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> OperationResult:
        """Import the connector's liked tracks with transaction management."""
        from src.domain.entities.progress import NullProgressEmitter

        emitter = progress_emitter or NullProgressEmitter()
        async with uow:
            return await self._import(
                command, uow, emitter, _display_name(command.connector, uow)
            )

    async def _import(
        self,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        display_name: str,
    ) -> OperationResult:
        """Fetch and store the connector's liked tracks in batches."""
        from src.domain.entities.progress import tracked_operation

        async with tracked_operation(
            emitter, f"Importing {display_name} Likes"
        ) as operation_id:
            return await self._import_inner(
                command, uow, emitter, operation_id, display_name
            )

    async def _import_inner(
        self,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        operation_id: str,
        display_name: str,
    ) -> OperationResult:
        from src.domain.entities.progress import create_progress_event

        service = command.connector
        batch_size = command.limit or settings.api.for_connector(service).batch_size
        checkpoint = (
            await uow.get_checkpoint_repository().get_or_create_sync_checkpoint(
                user_id=command.user_id, service=service, entity_type="likes"
            )
        )

        imported = 0
        already_synced = 0
        failed_ingests = 0
        batches = 0
        remote_total: int | None = None

        if command.force:
            cursor = None
            logger.info(
                "Force mode — starting full re-scan from offset 0, early stop disabled"
            )
        else:
            cursor = checkpoint.cursor

        likes_connector = resolve_liked_track_connector(service, uow)

        await emitter.emit_progress(
            create_progress_event(
                operation_id,
                current=0,
                total=None,
                message=f"Fetching liked tracks from {display_name}...",
            )
        )

        while True:
            if command.max_imports and imported >= command.max_imports:
                logger.info(f"Reached max imports: {command.max_imports}")
                break

            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=imported + already_synced,
                    total=remote_total,
                    message=f"Fetching batch {batches + 1}...",
                )
            )

            try:
                tracks, cursor, batch_total = await likes_connector.get_liked_tracks(
                    limit=batch_size, cursor=cursor
                )
            except Exception:
                logger.exception("Failed to fetch batch — saving progress")
                checkpoint = await update_checkpoint(
                    checkpoint,
                    uow,
                    checkpoint.last_timestamp or datetime.now(UTC),
                    cursor=cursor,
                    remote_total=remote_total,
                )
                await uow.commit()
                raise

            if batch_total is not None:
                remote_total = batch_total

            if not tracks:
                logger.info("No more tracks to import")
                break

            batch_time = datetime.now(UTC)
            repo = uow.get_connector_repository()

            # 1. Bulk-find existing tracks (1 query instead of N)
            connections: list[tuple[str, str]] = [
                (service, ct.connector_track_identifier) for ct in tracks
            ]

            try:
                existing_map = await repo.find_tracks_by_connectors(
                    connections, user_id=command.user_id
                )
            except Exception:
                logger.exception("Error bulk-finding tracks")
                existing_map = {}

            # 2. Partition into existing vs new
            new_tracks: list[ConnectorTrack] = []
            existing_ids: list[UUID] = []
            on_no_album: list[ConnectorTrack] = []
            # Map connector_track_identifier → ConnectorTrack for liked_at extraction
            ct_by_id: dict[str, ConnectorTrack] = {
                ct.connector_track_identifier: ct for ct in tracks
            }

            for ct in tracks:
                key = (service, ct.connector_track_identifier)
                existing_track = existing_map.get(key)
                if existing_track and existing_track.id:
                    existing_ids.append(existing_track.id)
                    if existing_track.album_id is None:
                        on_no_album.append(ct)
                else:
                    new_tracks.append(ct)

            # 3. Bulk-check like status for existing tracks (1 query)
            batch_already_synced = 0
            needs_likes: list[UUID] = []
            if existing_ids:
                like_repo = uow.get_like_repository()
                like_status = await like_repo.get_liked_status_batch(
                    existing_ids, [service, "mixd"], user_id=command.user_id
                )
                for track_id in existing_ids:
                    liked_on = like_status.get(track_id, set())
                    if all(s in liked_on for s in (service, "mixd")):
                        already_synced += 1
                        batch_already_synced += 1
                    else:
                        needs_likes.append(track_id)

            # 4. Bulk-ingest new tracks through the resolution service
            new_in_batch = 0
            ingest_failures = 0
            ingested: list[Track] = []
            if new_tracks:
                ingested, ingest_failures = await self.resolution.ingest_isolating(
                    service, new_tracks, uow, user_id=command.user_id, describe="likes"
                )
                failed_ingests += ingest_failures
                for track in ingested:
                    if track.id:
                        needs_likes.append(track.id)
                        new_in_batch += 1

            # The payload can name the album that the stored record does not.
            if on_no_album:
                _ = await self.resolution.ingest_isolating(
                    service, on_no_album, uow, user_id=command.user_id, describe="likes"
                )

            # 5. Build track_id → liked_at mapping from ConnectorTrack metadata
            liked_at_map: dict[UUID, datetime | None] = {}
            # Existing tracks: reverse-lookup via existing_map
            for (_conn, ct_identifier), track in existing_map.items():
                if track.id and track.id in needs_likes:
                    liked_at_map[track.id] = _parse_liked_at(
                        ct_by_id.get(ct_identifier)
                    )
            # Newly ingested tracks: lookup via connector_track_identifiers
            for ingested_track in ingested:
                if ingested_track.id and ingested_track.id not in liked_at_map:
                    external_id = ingested_track.connector_track_identifiers.get(
                        service
                    )
                    if external_id:
                        liked_at_map[ingested_track.id] = _parse_liked_at(
                            ct_by_id.get(external_id)
                        )

            # 6. Bulk-save likes for all tracks that need them
            if needs_likes:
                like_repo = uow.get_like_repository()
                like_entries: list[tuple[UUID, str, datetime | None]] = []
                for track_id in needs_likes:
                    track_liked_at = liked_at_map.get(track_id)
                    like_entries.extend(
                        (track_id, like_service, track_liked_at)
                        for like_service in (service, "mixd")
                    )
                try:
                    await like_repo.save_track_likes_batch(
                        like_entries, user_id=command.user_id
                    )
                    imported += len(needs_likes)
                except Exception as err:
                    # Contention must fail the run BEFORE the checkpoint
                    # advances past this page — swallowing it would skip the
                    # batch permanently; the next sync rewrites it instead.
                    if is_transient_contention(err):
                        raise
                    logger.exception("Error bulk-saving likes")

            batches += 1

            # Commit each batch incrementally so data survives machine restarts
            checkpoint = await update_checkpoint(
                checkpoint, uow, batch_time, cursor=cursor, remote_total=remote_total
            )
            await commit_batch(uow)

            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=imported + already_synced,
                    total=remote_total,
                    message=f"Fetching batch {batches + 1}...",
                )
            )

            # Early termination if this batch is mostly duplicates. Skipped in
            # force mode so the import pages through the entire library, and
            # for a page with a failed ingest: a thrown batch is not evidence
            # that the page was already synced.
            if (
                not command.force
                and ingest_failures == 0
                and new_in_batch == 0
                and batch_already_synced
                > len(tracks) * BusinessLimits.DUPLICATE_RATE_EARLY_STOP
            ):
                logger.info("Reached previously synced tracks, stopping")
                await emitter.emit_progress(
                    create_progress_event(
                        operation_id,
                        current=imported + already_synced,
                        total=remote_total,
                        message="Detected high duplicate rate, finishing...",
                    )
                )
                break

            if not cursor:
                logger.info(f"Completed import of all {display_name} likes")
                break

        # Always stamp the checkpoint on exit — regardless of which exit path was taken.
        # cursor is None when pagination completed naturally, preserving it for
        # the next run which should start from offset 0 (incremental sync).
        checkpoint = await update_checkpoint(
            checkpoint,
            uow,
            datetime.now(UTC),
            cursor=cursor,
            remote_total=remote_total,
        )
        logger.info(
            f"Import complete: {imported} imported, {already_synced} synced, "
            f"{failed_ingests} failed"
        )

        await uow.commit()  # commit checkpoint before "complete" SSE fires
        await complete_after_import(uow, user_id=command.user_id)
        result = OperationResult(operation_name=f"{display_name} Likes Import")
        total = imported + already_synced

        # Add summary metrics with display order
        result.summary_metrics.add(
            "imported", imported, "Likes Imported", significance=1
        )
        result.summary_metrics.add(
            "already_liked", already_synced, "Already Liked ✅", significance=2
        )
        result.summary_metrics.add("candidates", total, "Candidates", significance=3)
        if failed_ingests:
            result.summary_metrics.add(
                "failed", failed_ingests, "Could Not Import", significance=5
            )

        # Calculate and add success rate
        if total > 0:
            success_rate = (imported / total) * 100
            result.summary_metrics.add(
                "success_rate",
                success_rate,
                "Success Rate",
                format="percent",
                significance=4,
            )

        return result


def _parse_liked_at(ct: ConnectorTrack | None) -> datetime | None:
    """Parse liked_at from a ConnectorTrack's raw_metadata.

    Spotify stores the original liked timestamp as an ISO 8601 string
    in raw_metadata["liked_at"].
    """
    if ct is None or not hasattr(ct, "raw_metadata"):
        return None
    liked_at_str = ct.raw_metadata.get("liked_at")
    if liked_at_str and isinstance(liked_at_str, str):
        try:
            return datetime.fromisoformat(liked_at_str)
        except ValueError:
            return None
    return None


@define(slots=True)
class ExportLovesUseCase:
    """Exports locally liked tracks to a connector as "loved" tracks."""

    async def execute(
        self,
        command: ExportLovesCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> OperationResult:
        """Export liked tracks to the connector with transaction management."""
        from src.domain.entities.progress import NullProgressEmitter

        emitter = progress_emitter or NullProgressEmitter()
        async with uow:
            return await self._export(
                command, uow, emitter, _display_name(command.connector, uow)
            )

    async def _export(
        self,
        command: ExportLovesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        display_name: str,
    ) -> OperationResult:
        """Find unsynced likes and export them to the connector."""
        from src.domain.entities.progress import tracked_operation

        async with tracked_operation(
            emitter, f"Exporting Likes to {display_name}"
        ) as operation_id:
            return await self._export_inner(
                command, uow, emitter, operation_id, display_name
            )

    async def _export_inner(
        self,
        command: ExportLovesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        operation_id: str,
        display_name: str,
    ) -> OperationResult:
        from src.domain.entities.progress import create_progress_event

        service = command.connector
        batch_size = (
            command.batch_size or settings.api.for_connector(service).batch_size
        )
        checkpoint = (
            await uow.get_checkpoint_repository().get_or_create_sync_checkpoint(
                user_id=command.user_id, service=service, entity_type="likes_export"
            )
        )

        # Determine timestamp for filtering
        filter_time = command.override_date or checkpoint.last_timestamp
        if filter_time:
            logger.info(f"Incremental export since {filter_time}")

        # Get unsynced likes
        like_repo = uow.get_like_repository()
        unsynced = await like_repo.get_unsynced_likes(
            source_service="mixd",
            target_service=service,
            user_id=command.user_id,
            since_timestamp=filter_time,
        )

        total_mixd = await like_repo.count_liked_tracks(
            service="mixd", user_id=command.user_id
        )
        already_loved = total_mixd - len(unsynced)
        total_to_export = len(unsynced)

        if total_mixd > 0:
            logger.info(
                f"Export: {total_mixd} total, {already_loved} already loved "
                f"({already_loved / total_mixd * 100:.1f}%), {total_to_export} candidates"
            )
        else:
            logger.info(
                f"Export: no liked tracks in mixd, {total_to_export} candidates"
            )

        exported = 0
        filtered = 0
        errors = 0
        first_error: str | None = None
        love_connector = resolve_love_track_connector(service, uow)
        run_start = datetime.now(UTC)
        # updated_at of every like that does not reach EXPORTED; the checkpoint
        # is a low watermark over this outstanding work.
        failed_updated_at: list[datetime] = []

        for i in range(0, len(unsynced), batch_size):
            if command.max_exports and exported >= command.max_exports:
                logger.info(f"Reached max exports: {command.max_exports}")
                failed_updated_at.extend(
                    like.updated_at for like in unsynced[i:] if like.updated_at
                )
                break

            batch = unsynced[i : i + batch_size]

            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=exported,
                    total=total_to_export or None,
                    message=f"Loving track {exported + 1} of {total_to_export}...",
                )
            )

            # Batch-fetch all tracks for this batch (single query instead of N)
            track_repo = uow.get_track_repository()
            batch_track_ids = [like.track_id for like in batch]
            try:
                tracks_dict = await track_repo.find_tracks_by_ids(batch_track_ids)
            except Exception as e:
                logger.exception("Error batch-loading tracks for export")
                errors += len(batch)
                failed_updated_at.extend(
                    like.updated_at for like in batch if like.updated_at
                )
                if first_error is None:
                    first_error = f"batch track load failed: {e}"
                continue

            # Filter to exportable tracks (must have artists)
            tracks_to_export: list[Track] = []
            for like in batch:
                if command.max_exports and exported >= command.max_exports:
                    break

                if (track := tracks_dict.get(like.track_id)) and track.artists:
                    tracks_to_export.append(track)

            if not tracks_to_export:
                failed_updated_at.extend(
                    like.updated_at for like in batch if like.updated_at
                )
                continue

            # Process batch
            results = await self._process_batch(
                tracks_to_export,
                love_connector,
                uow,
                service=service,
                user_id=command.user_id,
            )

            exported_track_ids: set[UUID | None] = set()
            for result in results:
                match result.status:
                    case BatchItemStatus.EXPORTED:
                        exported += 1
                        exported_track_ids.add(result.track_id)
                    case BatchItemStatus.SKIPPED:
                        filtered += 1
                    case _:
                        errors += 1
                        if first_error is None and result.error:
                            first_error = result.error

            failed_updated_at.extend(
                like.updated_at
                for like in batch
                if like.updated_at and like.track_id not in exported_track_ids
            )
            await commit_batch(uow)

        logger.info(
            f"Export complete: {exported} exported, {filtered} skipped, {errors} errors"
        )

        # Low watermark: the next incremental window must include every like
        # that is still outstanding, so the mark is free to move backwards.
        watermark = min(failed_updated_at, default=run_start)
        _ = await update_checkpoint(checkpoint, uow, watermark - _CHECKPOINT_LOOKBACK)

        await uow.commit()  # commit checkpoint before "complete" SSE fires
        result = OperationResult(operation_name=f"{display_name} Likes Export")
        total_candidates = len(unsynced)
        attempted = exported + filtered + errors

        # Add summary metrics with display order
        result.summary_metrics.add("exported", exported, "Exported", significance=1)
        if filtered > 0:
            result.summary_metrics.add(
                "filtered", filtered, "Filtered (Not Found)", significance=2
            )
        if already_loved > 0:
            result.summary_metrics.add(
                "already_loved", already_loved, "Already Loved ✅", significance=3
            )
        if errors > 0:
            result.summary_metrics.add("errors", errors, "Errors", significance=4)
            # is_failure flips on the errors metric alone, but failure_message reads
            # only top-level metadata["error"] — without it the audit row and the log
            # persist "errors: N" with no reason.
            summary = f"{errors} of {total_candidates} likes failed to export"
            result.metadata["error"] = (
                f"{summary} (e.g. {first_error})" if first_error else summary
            )
        result.summary_metrics.add(
            "candidates", total_candidates, "Candidates", significance=5
        )

        # Calculate and add success rate
        if attempted > 0:
            success_rate = (exported / attempted) * 100
            result.summary_metrics.add(
                "success_rate",
                success_rate,
                "Success Rate",
                format="percent",
                significance=6,
            )

        return result

    async def _process_batch(
        self,
        tracks: list[Track],
        connector: LoveTrackConnector,
        uow: UnitOfWorkProtocol,
        *,
        service: str,
        user_id: str,
    ) -> list[BatchItemResult]:
        """Love one batch through the connector, then persist what stuck.

        One connector call and one like write per batch: ``love_tracks``
        returns one flag per input in input order, and ``False`` records an
        error for that item, so the batch is never abandoned because a
        single track failed. A track with no artists cannot be matched on
        any service and never reaches the connector.
        """
        results: list[BatchItemResult] = [
            BatchItemResult(
                status=BatchItemStatus.ERROR,
                track_id=track.id,
                error="No artists found",
            )
            for track in tracks
            if not track.artists
        ]
        lovable = [track for track in tracks if track.artists]
        if not lovable:
            return results

        try:
            outcomes = await connector.love_tracks([
                (track.artists[0].credited_name, track.title) for track in lovable
            ])
            paired = list(zip(lovable, outcomes, strict=True))
        except ConnectorActionRequiredError:
            # Every other batch is refused too, and the user has to act.
            raise
        except Exception as e:
            logger.exception("Error loving batch")
            results.extend(
                BatchItemResult(
                    status=BatchItemStatus.ERROR, track_id=track.id, error=str(e)
                )
                for track in lovable
            )
            return results

        exported: list[tuple[UUID, str, datetime | None]] = []
        for track, loved in paired:
            if not loved:
                results.append(
                    BatchItemResult(
                        status=BatchItemStatus.ERROR,
                        track_id=track.id,
                        error="connector rejected the love (see connector logs)",
                    )
                )
                continue
            if track.id:
                exported.append((track.id, service, None))
            results.append(
                BatchItemResult(status=BatchItemStatus.EXPORTED, track_id=track.id)
            )

        if exported:
            _ = await uow.get_like_repository().save_track_likes_batch(
                exported, user_id=user_id
            )
        return results


# -------------------------------------------------------------------------
# APPLICATION LAYER INTERFACES
# -------------------------------------------------------------------------


async def run_likes_import(
    user_id: str,
    *,
    connector: str,
    limit: int | None = None,
    max_imports: int | None = None,
    force: bool = False,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Import a connector's liked tracks into the local database."""
    from src.application.runner import execute_use_case

    command = ImportLikesCommand(
        user_id=user_id,
        connector=connector,
        limit=limit,
        max_imports=max_imports,
        force=force,
    )
    return await execute_use_case(
        lambda uow: ImportLikesUseCase().execute(command, uow, progress_emitter),
        user_id=user_id,
    )


async def run_loves_export(
    user_id: str,
    *,
    connector: str,
    batch_size: int | None = None,
    max_exports: int | None = None,
    override_date: datetime | None = None,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Export locally liked tracks to a connector as loved tracks."""
    from src.application.runner import execute_use_case

    command = ExportLovesCommand(
        user_id=user_id,
        connector=connector,
        batch_size=batch_size,
        max_exports=max_exports,
        override_date=override_date,
    )
    return await execute_use_case(
        lambda uow: ExportLovesUseCase().execute(command, uow, progress_emitter),
        user_id=user_id,
    )
