"""Apply active PlaylistAssignments to canonical metadata.

For each assignment, walks the cached connector playlist's tracks and
upserts ``TrackPreference`` / ``TrackTag`` rows with
``source="playlist_assignment"``. Manual metadata always wins via the
shared ``should_override`` source-priority rule. Per-apply membership
snapshots let us diff against the prior run and clear assignment-sourced
metadata for tracks that dropped out of the playlist.

Caller is responsible for refreshing the connector cache first. The service
answers for a playlist whose current tracks the user's own fetch has not
returned. If it refuses, withholds the tracks, or cannot be reached, the
assignments are skipped: what they wrote earlier stays, and the result reports
them.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from attrs import define

from src.application.services.connector_playlist_sync_service import (
    RefreshFailure,
    get_current_connector_playlists,
)
from src.application.use_cases._shared.batch_commit import commit_batch
from src.config import get_logger
from src.domain.entities.operations import (
    RESOLUTION_FAILURES_KEY,
    OperationResult,
    SummaryMetricCollection,
)
from src.domain.entities.playlist import SPOTIFY_CONNECTOR, ConnectorPlaylist
from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
)
from src.domain.entities.preference import (
    PREFERENCE_ORDER,
    PreferenceState,
    plan_preference_changes,
)
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.entities.shared import (
    ConnectorPlaylistIdentifier,
    JsonDict,
)
from src.domain.entities.tag import TagEvent, TrackTag
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class ApplyPlaylistAssignmentsCommand:
    user_id: str
    connector_name: str = SPOTIFY_CONNECTOR
    # None means "apply every assignment for the user" (the bulk CLI path);
    # a list scopes the apply to those ids (the Web UI's per-row path).
    assignment_ids: Sequence[UUID] | None = None


@define(frozen=True, slots=True)
class ApplyPlaylistAssignmentsResult:
    preferences_applied: int
    preferences_cleared: int
    tags_applied: int
    tags_cleared: int
    conflicts_logged: int
    assignments_processed: int
    # One entry for each playlist whose assignments were skipped.
    skipped: Sequence[RefreshFailure] = ()

    def raise_if_skipped(self) -> None:
        """Raise the reason for the first skip.

        For a caller that applies one assignment and answers at once.
        """
        for failure in self.skipped:
            raise failure.error


def apply_to_operation_result(
    result: ApplyPlaylistAssignmentsResult,
) -> OperationResult:
    """Map a background apply onto the result that its audit row records.

    A skipped playlist counts as an error, so the run ends as ``partial``, or as
    ``error`` if nothing was applied. It names each playlist and the reason.
    """
    metrics = SummaryMetricCollection()
    metrics.add(
        "assignments_processed", result.assignments_processed, "Assignments Applied"
    )
    metrics.add("tags_applied", result.tags_applied, "Tags Applied")
    metrics.add("tags_cleared", result.tags_cleared, "Tags Cleared")
    metrics.add("preferences_applied", result.preferences_applied, "Ratings Applied")
    metrics.add("preferences_cleared", result.preferences_cleared, "Ratings Cleared")
    metadata: JsonDict = {}
    if result.skipped:
        metrics.add("errors", len(result.skipped), "Playlists Skipped")
        metadata[RESOLUTION_FAILURES_KEY] = [
            {
                "connector_playlist_identifier": str(f.connector_playlist_identifier),
                "message": f.message,
            }
            for f in result.skipped
        ]
    return OperationResult(
        operation_name="apply_playlist_assignments",
        summary_metrics=metrics,
        metadata=metadata,
    )


async def _load_playlists(
    connector_name: str,
    connector_playlist_ids: Sequence[UUID],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> tuple[dict[UUID, ConnectorPlaylist], list[RefreshFailure]]:
    """Load the playlists with their tracks, and say why any are missing.

    The service answers for a playlist whose current tracks the user's own fetch
    has not returned.
    """
    cp_repo = uow.get_connector_playlist_repository()
    id_by_identifier = {
        ConnectorPlaylistIdentifier(identifier): cp_id
        for cp_id, identifier in (
            await cp_repo.get_identifiers(connector_name, connector_playlist_ids)
        ).items()
    }
    playlists, failures = await get_current_connector_playlists(
        connector_name, list(id_by_identifier), uow, user_id=user_id
    )
    await commit_batch(uow)
    return {
        cp_id: playlists[identifier]
        for identifier, cp_id in id_by_identifier.items()
        if identifier in playlists
    }, failures


def _parse_added_at(raw: str | None) -> datetime:
    """Spotify occasionally returns null for very old playlist rows;
    fallback keeps the apply moving rather than dropping tracks."""
    if raw is None:
        return datetime.now(UTC)
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return datetime.now(UTC)


@define(slots=True)
class ApplyPlaylistAssignmentsUseCase:
    async def execute(
        self,
        command: ApplyPlaylistAssignmentsCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> ApplyPlaylistAssignmentsResult:
        emitter = progress_emitter or NullProgressEmitter()
        async with uow:
            assignment_repo = uow.get_playlist_assignment_repository()
            assignments = (
                await assignment_repo.list_for_ids(
                    command.assignment_ids, user_id=command.user_id
                )
                if command.assignment_ids is not None
                else await assignment_repo.list_for_user(user_id=command.user_id)
            )
            # Empty path enters tracked_operation too — without it, an SSE
            # client polling for terminal events would never see one for a
            # zero-work run, leaving any waiting dialog stuck mid-flight.
            async with tracked_operation(
                emitter, "Applying playlist assignments"
            ) as operation_id:
                if not assignments:
                    return ApplyPlaylistAssignmentsResult(0, 0, 0, 0, 0, 0)
                return await self._apply_inner(
                    uow, command, assignments, emitter, operation_id
                )

    async def _apply_inner(
        self,
        uow: UnitOfWorkProtocol,
        command: ApplyPlaylistAssignmentsCommand,
        assignments: list[PlaylistAssignment],
        emitter: ProgressEmitter,
        operation_id: str,
    ) -> ApplyPlaylistAssignmentsResult:
        """Apply assignments with per-assignment progress events.

        Repos are re-fetched from the UoW (cheap dict lookups) so the
        body is self-contained and the parent ``execute`` doesn't have
        to forward five repo handles through the call signature.
        """
        assignment_repo = uow.get_playlist_assignment_repository()
        connector_repo = uow.get_connector_repository()
        pref_repo = uow.get_preference_repository()
        tag_repo = uow.get_tag_repository()

        assignments_by_cp: dict[UUID, list[PlaylistAssignment]] = {}
        for a in assignments:
            assignments_by_cp.setdefault(a.connector_playlist_id, []).append(a)

        # When assignment_ids is None the assignments span every connector;
        # only the playlists of this command's connector are loaded.
        playlists, skipped = await _load_playlists(
            command.connector_name,
            list(assignments_by_cp),
            uow,
            user_id=command.user_id,
        )

        all_connections = [
            (command.connector_name, item.connector_track_identifier)
            for cp in playlists.values()
            for item in cp.items
        ]
        track_by_key = (
            await connector_repo.find_tracks_by_connectors(
                all_connections, user_id=command.user_id
            )
            if all_connections
            else {}
        )

        desired_preferences: dict[UUID, tuple[PreferenceState, datetime]] = {}
        desired_tags: dict[UUID, dict[str, datetime]] = {}
        current_members_by_assignment: dict[UUID, list[PlaylistAssignmentMember]] = {}
        conflicts_logged = 0
        now = datetime.now(UTC)
        total = sum(len(assignments_by_cp[cp_id]) for cp_id in playlists)
        processed = 0

        for cp_id, cp in playlists.items():
            for assignment in assignments_by_cp[cp_id]:
                members: list[PlaylistAssignmentMember] = []
                for item in cp.items:
                    track = track_by_key.get((
                        command.connector_name,
                        item.connector_track_identifier,
                    ))
                    if track is None:
                        continue

                    added_at = _parse_added_at(item.added_at)
                    members.append(
                        PlaylistAssignmentMember(
                            user_id=command.user_id,
                            assignment_id=assignment.id,
                            track_id=track.id,
                            synced_at=now,
                        )
                    )

                    if assignment.action_type == "set_preference":
                        state = assignment.as_preference_state()
                        prior = desired_preferences.get(track.id)
                        if prior is None:
                            desired_preferences[track.id] = (state, added_at)
                        elif prior[0] != state:
                            conflicts_logged += 1
                            logger.warning(
                                "Conflicting preference assignments for track",
                                track_id=track.id,
                                existing=prior[0],
                                incoming=state,
                                connector_playlist_id=cp_id,
                            )
                            if PREFERENCE_ORDER[state] > PREFERENCE_ORDER[prior[0]]:
                                desired_preferences[track.id] = (
                                    state,
                                    added_at,
                                )
                    elif assignment.action_type == "add_tag":
                        tags_for_track = desired_tags.setdefault(track.id, {})
                        tags_for_track.setdefault(assignment.as_tag(), added_at)

                current_members_by_assignment[assignment.id] = members
                processed += 1
                await emitter.emit_progress(
                    create_progress_event(
                        operation_id=operation_id,
                        current=processed,
                        total=total,
                        message=f"Applied {processed} of {total} assignments",
                    )
                )

        prior_by_assignment = await assignment_repo.get_members_for_assignments(
            [a.id for a in assignments], user_id=command.user_id
        )
        # What a skipped assignment wrote earlier still stands, also against the
        # assignments that did run.
        held_preferences: dict[UUID, PreferenceState] = {}
        held_tags: set[tuple[UUID, str]] = set()
        for assignment in assignments:
            if assignment.id in current_members_by_assignment:
                continue
            for member in prior_by_assignment.get(assignment.id, []):
                if assignment.action_type == "add_tag":
                    held_tags.add((member.track_id, assignment.as_tag()))
                else:
                    state = assignment.as_preference_state()
                    held = held_preferences.get(member.track_id)
                    if held is None or PREFERENCE_ORDER[state] > PREFERENCE_ORDER[held]:
                        held_preferences[member.track_id] = state

        desired_preferences = {
            track_id: (state, preferred_at)
            for track_id, (state, preferred_at) in desired_preferences.items()
            if (held := held_preferences.get(track_id)) is None
            or PREFERENCE_ORDER[held] <= PREFERENCE_ORDER[state]
        }
        preferences_applied = 0
        if desired_preferences:
            existing_prefs = await pref_repo.get_preferences(
                list(desired_preferences), user_id=command.user_id
            )
            prefs_to_write, pref_events = plan_preference_changes(
                desired_preferences,
                existing_prefs,
                user_id=command.user_id,
                source="playlist_assignment",
            )
            if prefs_to_write:
                await pref_repo.set_preferences(prefs_to_write, user_id=command.user_id)
                await pref_repo.add_events(pref_events, user_id=command.user_id)
            preferences_applied = len(prefs_to_write)

        tags_to_write: list[TrackTag] = []
        for track_id, tag_map in desired_tags.items():
            for tag_value, tagged_at in tag_map.items():
                tags_to_write.append(
                    TrackTag.create(
                        user_id=command.user_id,
                        track_id=track_id,
                        raw_tag=tag_value,
                        tagged_at=tagged_at,
                        source="playlist_assignment",
                    )
                )
        tags_applied = 0
        if tags_to_write:
            created_tags = await tag_repo.add_tags(
                tags_to_write, user_id=command.user_id
            )
            tags_applied = len(created_tags)
            if created_tags:
                await tag_repo.add_events(
                    [
                        TagEvent(
                            user_id=command.user_id,
                            track_id=t.track_id,
                            tag=t.tag,
                            action="add",
                            source="playlist_assignment",
                            tagged_at=t.tagged_at,
                        )
                        for t in created_tags
                    ],
                    user_id=command.user_id,
                )

        # Diff prior vs current members of the assignments that ran; accumulate
        # cleared work across all assignments so the removal calls collapse
        # to two queries (one per metadata kind).
        removed_pref_track_ids: set[UUID] = set()
        removed_tag_pairs: list[tuple[UUID, str]] = []
        for assignment in assignments:
            current = current_members_by_assignment.get(assignment.id)
            if current is None:
                continue
            current_track_ids = {m.track_id for m in current}
            prior_track_ids = {
                m.track_id for m in prior_by_assignment.get(assignment.id, [])
            }
            removed = prior_track_ids - current_track_ids
            if not removed:
                continue
            if assignment.action_type == "set_preference":
                removed_pref_track_ids.update(removed - held_preferences.keys())
            elif assignment.action_type == "add_tag":
                tag_value = assignment.as_tag()
                removed_tag_pairs.extend(
                    (tid, tag_value)
                    for tid in removed
                    if (tid, tag_value) not in held_tags
                )

        preferences_cleared = 0
        if removed_pref_track_ids:
            preferences_cleared = await pref_repo.remove_preferences(
                list(removed_pref_track_ids),
                user_id=command.user_id,
                source="playlist_assignment",
            )

        tags_cleared = 0
        if removed_tag_pairs:
            cleared_pairs = await tag_repo.remove_tags(
                removed_tag_pairs,
                user_id=command.user_id,
                source="playlist_assignment",
            )
            tags_cleared = len(cleared_pairs)

        await assignment_repo.replace_members_for_assignments(
            current_members_by_assignment, user_id=command.user_id
        )

        await uow.commit()

        logger.info(
            "Playlist assignment apply complete",
            assignments=processed,
            playlists_skipped=len(skipped),
            preferences_applied=preferences_applied,
            preferences_cleared=preferences_cleared,
            tags_applied=tags_applied,
            tags_cleared=tags_cleared,
            conflicts=conflicts_logged,
        )

        return ApplyPlaylistAssignmentsResult(
            preferences_applied=preferences_applied,
            preferences_cleared=preferences_cleared,
            tags_applied=tags_applied,
            tags_cleared=tags_cleared,
            conflicts_logged=conflicts_logged,
            assignments_processed=processed,
            skipped=skipped,
        )


async def run_apply_playlist_assignments(
    user_id: str,
    connector_name: str = SPOTIFY_CONNECTOR,
    assignment_ids: Sequence[UUID] | None = None,
    progress_emitter: ProgressEmitter | None = None,
) -> ApplyPlaylistAssignmentsResult:
    """Convenience wrapper for route and CLI handlers."""
    from src.application.runner import execute_use_case

    command = ApplyPlaylistAssignmentsCommand(
        user_id=user_id,
        connector_name=connector_name,
        assignment_ids=assignment_ids,
    )
    return await execute_use_case(
        lambda uow: ApplyPlaylistAssignmentsUseCase().execute(
            command, uow, progress_emitter
        ),
        user_id=user_id,
    )
