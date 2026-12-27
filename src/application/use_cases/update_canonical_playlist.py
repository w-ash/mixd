"""Updates internal playlists by adding, removing, or reordering tracks.

Manages playlist modifications in the local database without syncing to external
music services. Supports both append mode (add tracks to end) and differential
mode (calculate minimal changes to transform current playlist into target state).
"""

from datetime import UTC, datetime

from attrs import define, evolve, field

from src.application.services.metrics_application_service import (
    MetricsApplicationService,
)
from src.application.use_cases._shared.command_validators import non_empty_string
from src.application.use_cases._shared.metric_config import (
    MetricConfigProvider,
    default_metric_config,
)
from src.application.use_cases._shared.playlist_resolver import require_playlist
from src.application.use_cases._shared.playlist_results import PlaylistChanges
from src.application.utilities.timing import ExecutionTimer
from src.config import get_logger
from src.domain.entities import utc_now_factory
from src.domain.entities.playlist import ConnectorPlaylist, Playlist
from src.domain.entities.track import Track, TrackList
from src.domain.playlist.append import select_appendable_entries
from src.domain.playlist.edits import PlaylistSlot, plan_playlist_edits
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class UpdateCanonicalPlaylistCommand:
    """Command containing all data needed to update a playlist.

    Args:
        playlist_id: Internal database ID of playlist to modify
        new_tracklist: Target tracks the playlist should contain after update
        dry_run: If True, calculate changes but don't save to database
        append_mode: If True, add tracks to end; if False, replace entire playlist
        playlist_name: New name for playlist (optional)
        playlist_description: New description for playlist (optional)
        metadata: Additional custom metadata to store
        timestamp: When this command was created
    """

    user_id: str
    playlist_id: str = field(validator=non_empty_string)
    new_tracklist: TrackList = field(factory=TrackList)
    connector_playlist: ConnectorPlaylist | None = None
    dry_run: bool = False
    append_mode: bool = False  # True=append, False=overwrite with preservation
    playlist_name: str | None = None  # Optional name update
    playlist_description: str | None = None  # Optional description update
    metadata: dict[str, object] = field(factory=dict)
    timestamp: datetime = field(factory=utc_now_factory)


@define(frozen=True, slots=True)
class UpdateCanonicalPlaylistResult:
    """The updated playlist, and what changed in it."""

    playlist: Playlist
    changes: PlaylistChanges = field(factory=PlaylistChanges)
    execution_time_ms: int = 0


def _changes_between(current: Playlist, target: Playlist) -> PlaylistChanges:
    """What it takes to get from one list of songs to the other.

    Only for the numbers and the history: the repository finds the rows to write.
    """

    def slots(songs: list[Track]) -> list[PlaylistSlot]:
        return [PlaylistSlot(song.id, str(song.id)) for song in songs]

    return PlaylistChanges.from_edits(
        plan_playlist_edits(slots(current.tracks), slots(target.tracks)),
        {song.id: song for song in (*target.tracks, *current.tracks)},
    )


@define(slots=True)
class UpdateCanonicalPlaylistUseCase:
    """Updates playlists stored in the local database.

    Handles two update modes:
    1. Append mode: Adds new tracks to the end of existing playlist
    2. Differential mode: Calculates minimal changes to transform current
       playlist into target state, preserving as many existing tracks as possible

    Also extracts music metadata from track connector data for analytics.
    """

    metric_config: MetricConfigProvider = field(factory=default_metric_config)
    metrics_service: MetricsApplicationService = field(init=False)

    def __attrs_post_init__(self) -> None:
        self.metrics_service = MetricsApplicationService(
            metric_config=self.metric_config
        )

    async def execute(
        self,
        command: UpdateCanonicalPlaylistCommand,
        uow: UnitOfWorkProtocol,
        *,
        commit: bool = True,
    ) -> UpdateCanonicalPlaylistResult:
        """Updates a playlist with new tracks and optionally new metadata.

        Args:
            command: Contains playlist ID, target tracks, and update options
            uow: Database transaction manager and repository access

        Returns:
            Result containing updated playlist and operation statistics

        Raises:
            ValueError: If playlist ID is invalid or command execution fails
        """
        timer = ExecutionTimer()

        logger.info(
            "Starting canonical playlist update",
            playlist_id=command.playlist_id,
            track_count=len(command.new_tracklist.tracks),
            dry_run=command.dry_run,
        )

        if not commit:
            return await self._update_playlist(command, uow, timer, commit=False)

        async with uow:
            try:
                result = await self._update_playlist(command, uow, timer)
            except Exception as e:
                # Explicit rollback on business logic failure
                await uow.rollback()
                logger.error(
                    "Canonical playlist update failed",
                    error=str(e),
                    playlist_id=command.playlist_id,
                )
                raise
            else:
                return result

    async def _update_playlist(
        self,
        command: UpdateCanonicalPlaylistCommand,
        uow: UnitOfWorkProtocol,
        timer: ExecutionTimer,
        *,
        commit: bool = True,
    ) -> UpdateCanonicalPlaylistResult:
        """Applies the requested metadata/track updates and builds the result."""
        # Step 1: Resolve current state + the target playlist to reconcile against.
        current_playlist = await require_playlist(
            command.playlist_id, uow, user_id=command.user_id
        )
        processed_playlist = await self._resolve_target(command, current_playlist, uow)

        # A save writes the complete list, so the playlist is locked and read again:
        # an edit made since the first read would be lost. Step 1 can resolve many
        # tracks, so the lock waits until here.
        has_new_entries = (
            bool(command.new_tracklist.tracks) or command.connector_playlist is not None
        )
        if has_new_entries and not command.dry_run:
            current_playlist = await uow.get_playlist_repository().get_playlist_by_id(
                current_playlist.id, user_id=command.user_id, for_update=True
            )

        # Step 2: Handle metadata updates (name/description)
        if (
            command.playlist_name is not None
            or command.playlist_description is not None
        ):
            current_playlist = await self._update_playlist_metadata(
                current_playlist, command, uow
            )

        # Short-circuit: metadata-only update (no tracks, no connector playlist)
        if not has_new_entries:
            if commit and not command.dry_run:
                await uow.commit()
            return UpdateCanonicalPlaylistResult(
                playlist=current_playlist,
                execution_time_ms=timer.stop(),
            )

        # Step 3: Handle track updates based on mode
        if command.append_mode:
            result_playlist, changes = await self._apply_append(
                current_playlist, processed_playlist, uow, command.dry_run
            )
        else:
            # Complete no-op test: same positions (resolved AND unresolved) in
            # the same order. The songs alone would miss an unresolved-only change
            # or a resolved/unresolved reorder.
            if current_playlist.membership_keys == processed_playlist.membership_keys:
                logger.info("No changes detected, playlist already up to date")
                return UpdateCanonicalPlaylistResult(
                    playlist=current_playlist,
                    execution_time_ms=timer.stop(),
                )

            changes = _changes_between(current_playlist, processed_playlist)
            result_playlist = current_playlist
            if not command.dry_run:
                result_playlist = await self._save_membership(
                    current_playlist, processed_playlist, uow
                )

        # Extract metrics from new tracks and commit (only for non-dry runs;
        # the caller owns the boundary when commit=False).
        if not command.dry_run:
            await self.metrics_service.extract_track_metrics(
                processed_playlist.tracks, uow, user_id=command.user_id
            )
            if commit:
                await uow.commit()

        result = UpdateCanonicalPlaylistResult(
            playlist=result_playlist,
            changes=changes,
            execution_time_ms=timer.stop(),
        )

        logger.info(
            "Canonical playlist update completed",
            playlist_id=command.playlist_id,
            changes=changes.total,
            execution_time_ms=timer.elapsed_ms,
            dry_run=command.dry_run,
        )

        return result

    async def _resolve_target(
        self,
        command: UpdateCanonicalPlaylistCommand,
        current_playlist: Playlist,
        uow: UnitOfWorkProtocol,
    ) -> Playlist:
        """Resolve the command's source into the target Playlist to reconcile against.

        A ConnectorPlaylist is ingested by the processing service (which builds
        the complete ordered entries — resolved AND unresolved). A bare TrackList
        is wrapped under the existing name with a fresh ``added_at`` for its new
        entries.
        """
        source_data = command.new_tracklist
        if command.connector_playlist is not None:
            from src.application.services.connector_playlist_processing_service import (
                ConnectorPlaylistProcessingService,
            )

            processing_service = ConnectorPlaylistProcessingService()
            source_data = await processing_service.process_connector_playlist(
                command.connector_playlist, uow, user_id=command.user_id
            )

        if isinstance(source_data, Playlist):
            return source_data
        return Playlist.from_tracklist(
            name=current_playlist.name,  # Use existing name
            tracklist=source_data,
            user_id=command.user_id,
            added_at=datetime.now(UTC),  # Timestamp for new tracks
        )

    async def _save_membership(
        self,
        current_playlist: Playlist,
        target_playlist: Playlist,
        uow: UnitOfWorkProtocol,
    ) -> Playlist:
        """Persists the target membership, preserving identity for unchanged rows.

        Hands the repository the COMPLETE desired entry list — resolved AND
        unresolved positions, in source order — and lets its membership matching
        compute the minimal row delta (preserving record id + added_at for tracks
        already present).
        """
        updated_entries = current_playlist.reconcile_entries_from(target_playlist)
        return await uow.get_playlist_repository().save_playlist(
            current_playlist.with_entries(updated_entries).with_metadata({
                **current_playlist.metadata,
                "last_updated": datetime.now(UTC).isoformat(),
            })
        )

    async def _update_playlist_metadata(
        self,
        current_playlist: Playlist,
        command: UpdateCanonicalPlaylistCommand,
        uow: UnitOfWorkProtocol,
    ) -> Playlist:
        """Write the name and the description that the command gives.

        Writes nothing else: a change of only these loads the entries without a
        lock, and saving them would undo an edit made since.
        """
        logger.info("Updating playlist metadata", playlist_id=current_playlist.id)
        await uow.get_playlist_repository().update_details(
            current_playlist.id,
            user_id=command.user_id,
            name=command.playlist_name,
            description=command.playlist_description,
        )
        updated = current_playlist
        if command.playlist_name is not None:
            updated = evolve(updated, name=command.playlist_name)
        if command.playlist_description is not None:
            updated = evolve(updated, description=command.playlist_description)
        return updated

    async def _apply_append(
        self,
        current_playlist: Playlist,
        new_playlist: Playlist,
        uow: UnitOfWorkProtocol,
        dry_run: bool,
    ) -> tuple[Playlist, PlaylistChanges]:
        """Persists the deduped appended entries at the end of the playlist.

        The dedup-vs-append decision is the pure ``select_appendable_entries``
        domain function (tracks already present are dropped; unresolved positions
        are kept). This method owns only the persistence: build the appended
        playlist, stamp ``last_updated``, and save — unless ``dry_run``.

        Returns:
            The playlist, and the songs that it gained
        """
        new_entries = select_appendable_entries(
            current_playlist.entries, new_playlist.entries
        )
        if not new_entries:
            logger.info("No new entries to append")
            return current_playlist, PlaylistChanges()

        logger.info(f"Appending {len(new_entries)} new entries to playlist")
        changes = PlaylistChanges(
            added=[entry.track for entry in new_entries if entry.track is not None]
        )
        appended = current_playlist.with_entries(current_playlist.entries + new_entries)

        if dry_run:
            return appended, changes

        saved_playlist = await uow.get_playlist_repository().save_playlist(
            appended.with_metadata({
                **current_playlist.metadata,
                "last_updated": datetime.now(UTC).isoformat(),
                "entries_appended": len(new_entries),
            })
        )
        return saved_playlist, changes
