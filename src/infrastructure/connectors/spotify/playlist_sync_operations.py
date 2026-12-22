"""Spotify differential playlist synchronization operations.

Handles minimal playlist updates (add/remove/move) with canonical URI resolution.
"""

from collections import defaultdict
from collections.abc import Awaitable, Callable
from uuid import UUID

from attrs import define, evolve, field

from src.config import get_logger
from src.config.constants import BusinessLimits
from src.domain.entities.shared import JsonDict
from src.domain.playlist import (
    PlaylistOperation,
    PlaylistOperationType,
    PlaylistOpsOutcome,
)
from src.domain.repositories.track import TrackRepositoryProtocol
from src.infrastructure.connectors.spotify.client import SpotifyAPIClient

logger = get_logger(__name__).bind(service="spotify_playlist_sync")

# An executor applies one operation group and returns
# (snapshot_id, failed_count, attempted_count): how many submitted operations did
# not apply, and how many were actually submitted (post-validation/bounds). Ops in
# the group that were never submitted show up as ``attempted < len(group)`` and are
# accounted as ``dropped`` by the caller.
type _OperationExecutor = Callable[
    [str, list[PlaylistOperation], str | None],
    Awaitable[tuple[str | None, int, int]],
]


@define(frozen=True, slots=True)
class _ValidOp:
    """A validated operation with its guaranteed Spotify URI.

    ``uri`` is the non-optional ``spotify:track:`` URI. ``old_position`` is
    None only where the op type permits it (ADD, position-less REMOVE);
    MOVE validation guarantees an int.
    """

    uri: str
    old_position: int | None
    operation: PlaylistOperation


@define(slots=True)
class SpotifyPlaylistSyncOperations:
    """Differential playlist sync: URI resolution → remove → move → add."""

    client: SpotifyAPIClient = field()

    async def execute_playlist_operations(
        self,
        playlist_id: str,
        operations: list[PlaylistOperation],
        snapshot_id: str | None = None,
        track_repo: TrackRepositoryProtocol | None = None,
    ) -> PlaylistOpsOutcome:
        """Execute differential playlist operations with URI translation."""
        requested = len(operations)
        if not operations:
            return PlaylistOpsOutcome(snapshot_id, requested=0, failed=0)

        logger.info(
            "Executing playlist operations",
            playlist_id=playlist_id,
            total=len(operations),
        )

        # Resolve canonical URIs to Spotify URIs
        if track_repo:
            operations = await self._resolve_canonical_uris_to_spotify(
                operations, track_repo
            )
            logger.info(f"Resolved {len(operations)} operations after URI translation")

        # Group by type
        ops_by_type: dict[PlaylistOperationType, list[PlaylistOperation]] = {
            PlaylistOperationType.REMOVE: [],
            PlaylistOperationType.MOVE: [],
            PlaylistOperationType.ADD: [],
        }
        for op in operations:
            ops_by_type[op.operation_type].append(op)

        logger.info(
            "Operations breakdown",
            removes=len(ops_by_type[PlaylistOperationType.REMOVE]),
            moves=len(ops_by_type[PlaylistOperationType.MOVE]),
            adds=len(ops_by_type[PlaylistOperationType.ADD]),
        )

        # Execute in optimal order: remove → move → add
        groups: tuple[tuple[str, PlaylistOperationType, _OperationExecutor], ...] = (
            ("remove", PlaylistOperationType.REMOVE, self._execute_remove_operations),
            ("move", PlaylistOperationType.MOVE, self._execute_move_operations),
            ("add", PlaylistOperationType.ADD, self._execute_add_operations),
        )
        current_snapshot = snapshot_id
        total_failed = 0
        total_attempted = 0
        try:
            for name, op_type, executor in groups:
                (
                    current_snapshot,
                    failed,
                    attempted,
                ) = await self._execute_operation_group(
                    name, playlist_id, ops_by_type[op_type], current_snapshot, executor
                )
                total_failed += failed
                total_attempted += attempted
            # Ops requested but never submitted (URI-resolution misses, validation
            # or move-bounds filtering) are dropped, not failed — surfaced so the
            # caller can report "N synced, M unmapped" rather than a silent SYNCED.
            dropped = requested - total_attempted
            logger.info(
                "All operations completed",
                final_snapshot=current_snapshot,
                failed=total_failed,
                dropped=dropped,
            )

        except Exception as e:
            logger.error(
                "Playlist operations failed",
                error=str(e),
                error_type=type(e).__name__,
            )
            raise
        else:
            return PlaylistOpsOutcome(
                current_snapshot,
                requested=requested,
                failed=total_failed,
                dropped=dropped,
            )

    async def _execute_operation_group(
        self,
        operation_name: str,
        playlist_id: str,
        operations: list[PlaylistOperation],
        snapshot_id: str | None,
        executor: _OperationExecutor,
    ) -> tuple[str | None, int, int]:
        """Execute a group of operations; return (snapshot, failed, attempted)."""
        if not operations:
            return snapshot_id, 0, 0

        logger.info(f"Executing {len(operations)} {operation_name} operations")
        try:
            new_snapshot, failed, attempted = await executor(
                playlist_id, operations, snapshot_id
            )
            logger.info(f"{operation_name.capitalize()} operations completed")
        except Exception as e:
            logger.error(
                f"{operation_name.capitalize()} operations failed",
                error=str(e),
                error_type=type(e).__name__,
            )
            raise
        else:
            return new_snapshot, failed, attempted

    async def _resolve_canonical_uris_to_spotify(
        self, operations: list[PlaylistOperation], track_repo: TrackRepositoryProtocol
    ) -> list[PlaylistOperation]:
        """Convert canonical URIs to Spotify URIs via database lookup."""
        # Collect canonical track IDs
        canonical_ids: set[UUID] = set()
        for op in operations:
            if op.spotify_uri and op.spotify_uri.startswith("canonical:"):
                try:
                    track_id = UUID(op.spotify_uri.split(":", 1)[1])
                    canonical_ids.add(track_id)
                except ValueError, IndexError:
                    logger.warning("Invalid canonical URI", uri=op.spotify_uri)

        if not canonical_ids:
            # All operations already have Spotify URIs
            return [op for op in operations if op.spotify_uri]

        logger.info(
            f"Loading {len(canonical_ids)} tracks for URI resolution",
            sample_ids=sorted(canonical_ids)[
                : BusinessLimits.DEBUG_LOG_TRUNCATION_LIMIT
            ],
        )

        # Bulk load tracks
        track_map = await track_repo.find_tracks_by_ids(list(canonical_ids))
        logger.info(f"Found {len(track_map)}/{len(canonical_ids)} tracks in database")

        # Resolve operations
        resolved: list[PlaylistOperation] = []
        stats: dict[str, int] = {
            "resolved": 0,
            "missing_track": 0,
            "missing_spotify_id": 0,
        }

        for op in operations:
            if not op.spotify_uri:
                continue

            if op.spotify_uri.startswith("canonical:"):
                try:
                    track_id = UUID(op.spotify_uri.split(":", 1)[1])
                except ValueError, IndexError:
                    continue

                track = track_map.get(track_id)

                if not track:
                    stats["missing_track"] += 1
                    continue

                spotify_id = track.connector_track_identifiers.get("spotify")
                if not spotify_id:
                    stats["missing_spotify_id"] += 1
                    logger.warning(
                        "Track missing Spotify ID",
                        canonical_id=track_id,
                        title=track.title,
                    )
                    continue

                resolved.append(evolve(op, spotify_uri=f"spotify:track:{spotify_id}"))
                stats["resolved"] += 1

            elif op.spotify_uri.startswith("spotify:track:"):
                resolved.append(op)

        logger.info(
            "URI resolution complete",
            resolved=stats["resolved"],
            missing_track=stats["missing_track"],
            missing_spotify_id=stats["missing_spotify_id"],
            total_output=len(resolved),
        )

        return resolved

    def _validate_operations(
        self, operations: list[PlaylistOperation], operation_type: PlaylistOperationType
    ) -> list[_ValidOp]:
        """Filter operations safe to submit; wrap each with its Spotify URI."""
        valid: list[_ValidOp] = []

        for op in operations:
            # Common validation
            if not op.spotify_uri:
                continue
            if not op.spotify_uri.startswith("spotify:track:"):
                continue

            # Type-specific validation
            if operation_type == PlaylistOperationType.ADD and op.position < 0:
                continue
            if operation_type == PlaylistOperationType.MOVE:
                if op.old_position is None:
                    continue
                if op.old_position < 0 or op.position < 0:
                    continue

            valid.append(_ValidOp(op.spotify_uri, op.old_position, op))

        if len(valid) < len(operations):
            logger.info(
                f"Filtered {operation_type.value} operations",
                valid=len(valid),
                invalid=len(operations) - len(valid),
            )

        return valid

    async def _execute_remove_operations(
        self,
        playlist_id: str,
        remove_ops: list[PlaylistOperation],
        snapshot_id: str | None,
    ) -> tuple[str | None, int, int]:
        """Execute remove operations batched by track URI; (snapshot, failed, attempted)."""
        valid_ops = self._validate_operations(remove_ops, PlaylistOperationType.REMOVE)
        if not valid_ops:
            return snapshot_id, 0, 0

        # Group by URI with positions using defaultdict
        tracks_to_remove: defaultdict[str, list[int]] = defaultdict(list)
        for op in valid_ops:
            if op.old_position is not None:
                tracks_to_remove[op.uri].append(op.old_position)

        # Build items list
        items: list[JsonDict] = [
            {"uri": uri, "positions": positions}
            for uri, positions in tracks_to_remove.items()
        ]

        # Batch execution
        current_snapshot = snapshot_id
        total_batches = (len(items) + 99) // 100
        failed_batches = 0
        failed_items = 0

        for i in range(0, len(items), 100):
            batch = items[i : i + 100]
            try:
                current_snapshot, batch_failed = await self._submit_remove_batch(
                    playlist_id, batch, current_snapshot
                )
                if batch_failed:
                    failed_items += len(batch)
                failed_batches += batch_failed

            except Exception as e:
                failed_batches += 1
                failed_items += len(batch)
                logger.error(
                    f"Remove batch {i // 100 + 1}/{total_batches} failed",
                    error=str(e),
                )

        if failed_batches == total_batches:
            raise RuntimeError(
                f"All {total_batches} remove batches failed for playlist {playlist_id}"
            )

        return current_snapshot, failed_items, len(valid_ops)

    async def _submit_remove_batch(
        self,
        playlist_id: str,
        batch: list[JsonDict],
        current_snapshot: str | None,
    ) -> tuple[str | None, int]:
        """Submit one remove batch; return (snapshot, 1 if no-op result else 0)."""
        result = await self.client.playlist_remove_specific_occurrences_of_items(
            playlist_id=playlist_id,
            items=batch,
            snapshot_id=current_snapshot,
        )
        if result:
            current_snapshot = result.snapshot_id
            batch_failed = 0
        else:
            batch_failed = 1

        return current_snapshot, batch_failed

    async def _execute_individually[T](
        self,
        name: str,
        playlist_id: str,
        ops: list[T],
        submit: Callable[[T], Awaitable[bool]],
    ) -> tuple[int, int]:
        """Submit ops one by one; return (successful, failed).

        Raises RuntimeError when every submitted op failed.
        """
        successful = 0
        failed = 0

        for op in ops:
            try:
                op_ok = await submit(op)
            except Exception as e:
                failed += 1
                logger.error(f"{name.capitalize()} operation failed: {e}")
                continue
            if op_ok:
                successful += 1
            else:
                failed += 1

        logger.info(
            f"{name.capitalize()} operations: {successful} succeeded, {failed} failed"
        )

        if failed > 0 and successful == 0:
            raise RuntimeError(
                f"All {len(ops)} {name} operations failed for playlist {playlist_id}"
            )

        return successful, failed

    async def _execute_add_operations(
        self,
        playlist_id: str,
        add_ops: list[PlaylistOperation],
        snapshot_id: str | None,
    ) -> tuple[str | None, int, int]:
        """Execute add operations individually; return (snapshot, failed, attempted)."""
        valid_ops = self._validate_operations(add_ops, PlaylistOperationType.ADD)
        if not valid_ops:
            return snapshot_id, 0, 0

        async def submit(op: _ValidOp) -> bool:
            result = await self.client.playlist_add_items(
                playlist_id=playlist_id,
                items=[op.uri],
                position=op.operation.position,
            )
            # A falsy result means the client suppressed an HTTP/network error
            # (_api_call returns None for _SUPPRESS_ERRORS) rather than raising —
            # count it as failed, mirroring remove/move.
            if not result:
                logger.error(
                    "Add operation returned no snapshot (suppressed API error)",
                    spotify_uri=op.uri,
                )
                return False
            return True

        successful, failed = await self._execute_individually(
            "add", playlist_id, valid_ops, submit
        )

        # Fetch updated snapshot after successful adds
        if successful > 0:
            snapshot_id = await self._get_updated_snapshot(playlist_id, snapshot_id)

        return snapshot_id, failed, len(valid_ops)

    async def _execute_move_operations(
        self,
        playlist_id: str,
        move_ops: list[PlaylistOperation],
        snapshot_id: str | None,
    ) -> tuple[str | None, int, int]:
        """Execute move operations individually; return (snapshot, failed, attempted)."""
        valid_ops = self._validate_operations(move_ops, PlaylistOperationType.MOVE)
        if not valid_ops:
            return snapshot_id, 0, 0

        # Get current playlist size for bounds checking
        try:
            playlist_info = await self.client.get_playlist(playlist_id)
            current_track_count = (
                playlist_info.items.total
                if playlist_info and playlist_info.items
                else None
            )
        except Exception as e:
            logger.warning(f"Could not fetch playlist size: {e}")
            current_track_count = None

        # (old_position, position) pairs inside the playlist's bounds. The
        # None check narrows the type — MOVE validation guarantees an int.
        moves: list[tuple[int, int]] = [
            (op.old_position, op.operation.position)
            for op in valid_ops
            if op.old_position is not None
            and (
                current_track_count is None
                or (
                    op.old_position < current_track_count
                    and op.operation.position <= current_track_count
                )
            )
        ]

        if not moves:
            return snapshot_id, 0, 0

        if len(moves) < len(valid_ops):
            logger.info(
                "Filtered out-of-bounds move operations",
                valid=len(moves),
                invalid=len(valid_ops) - len(moves),
            )

        current_snapshot = snapshot_id

        async def submit(move: tuple[int, int]) -> bool:
            nonlocal current_snapshot
            old_position, new_position = move
            current_snapshot, op_ok = await self._submit_move_operation(
                playlist_id, old_position, new_position, current_snapshot
            )
            return op_ok

        _, failed = await self._execute_individually("move", playlist_id, moves, submit)

        return current_snapshot, failed, len(moves)

    async def _submit_move_operation(
        self,
        playlist_id: str,
        range_start: int,
        insert_before: int,
        current_snapshot: str | None,
    ) -> tuple[str | None, bool]:
        """Submit one reorder op; return (snapshot, True if applied)."""
        result = await self.client.playlist_reorder_items(
            playlist_id=playlist_id,
            range_start=range_start,
            insert_before=insert_before,
            range_length=1,
            snapshot_id=current_snapshot,
        )

        if result:
            current_snapshot = result.snapshot_id
            op_ok = True
        else:
            op_ok = False

        return current_snapshot, op_ok

    async def _get_updated_snapshot(
        self, playlist_id: str, fallback: str | None
    ) -> str | None:
        """Fetch updated playlist snapshot ID."""
        try:
            playlist_info = await self.client.get_playlist(playlist_id)
        except Exception as e:
            logger.warning(f"Could not fetch updated snapshot: {e}")
            return fallback
        else:
            return playlist_info.snapshot_id or fallback if playlist_info else fallback
