"""Apply the playlist rules of one service: rate and tag the songs of its playlists.

A rule only gives, and it handles each song once: when the song appears in the
playlist, or when the service says that it was added again since. What the user changes
afterwards stays, also a tag that they took off. A song that leaves its playlist keeps
what it got.

A playlist that gives no answer changes nothing, and that is no run of its rules. Only
an entry that is matched to a song gets something.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
import time
from typing import Final
from uuid import UUID

from attrs import Factory, define, evolve

from src.application.services.connector_playlist_processing_service import (
    ConnectorPlaylistProcessingService,
)
from src.application.services.connector_playlist_sync_service import (
    RefreshFailure,
    fetch_connector_playlist,
    refuse_what_shows_late,
)
from src.application.use_cases._shared.after_import import complete_after_import
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.config import get_logger
from src.domain.entities.operations import (
    RESOLUTION_FAILURES_KEY,
    OperationResult,
    SummaryMetricCollection,
)
from src.domain.entities.playlist import ConnectorPlaylist
from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
)
from src.domain.entities.preference import (
    PreferenceState,
    plan_preference_changes,
    turned_down_since,
)
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.entities.shared import ConnectorPlaylistIdentifier, JsonDict
from src.domain.entities.tag import TagEvent, TrackTag
from src.domain.entities.track import Track
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    PlaylistAccessRefusedError,
    PlaylistTracksUnavailableError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# Before every rating. Without a date, nobody knows if a song was added later.
_EVER: Final = datetime.min.replace(tzinfo=UTC)


@define(frozen=True, slots=True)
class ApplyPlaylistAssignmentsCommand:
    """Whose rules to apply, and for the playlists of which service."""

    user_id: str
    service: str
    # Begin no playlist after so long. None: read them all.
    time_limit: timedelta | None = None


@define(frozen=True, slots=True)
class ApplyPlaylistAssignmentsResult:
    preferences_applied: int = 0
    tags_applied: int = 0
    assignments_processed: int = 0
    # How many playlists the time limit left for the next run.
    playlists_left: int = 0
    # One entry for each playlist whose rules were skipped.
    skipped: Sequence[RefreshFailure] = ()


def apply_to_operation_result(
    result: ApplyPlaylistAssignmentsResult,
) -> OperationResult:
    """Map a run onto the result that its audit row records.

    A skipped playlist counts as an error, so the run ends as ``partial``, or as
    ``error`` if nothing was applied. It names each playlist and the reason.
    """
    metrics = SummaryMetricCollection()
    metrics.add("assignments_processed", result.assignments_processed, "Rules Applied")
    metrics.add("tags_applied", result.tags_applied, "Tags Added")
    metrics.add("preferences_applied", result.preferences_applied, "Songs Rated")
    if result.playlists_left:
        metrics.add("playlists_left", result.playlists_left, "Left for the Next Run")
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


def _added_at(raw: str | None) -> datetime | None:
    """The date of an entry, if the service gives one that can be read."""
    if raw is None:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


type _NewSongs = Mapping[UUID, Sequence[tuple[PlaylistAssignment, datetime | None]]]
"""Of each new song: the rules that it is new to, and when it was added."""


def _dated_songs(
    playlist: ConnectorPlaylist, songs: Mapping[str, Track]
) -> dict[UUID, datetime | None]:
    """The songs of the matched entries, each with the date when it was added."""
    dated: dict[UUID, datetime | None] = {}
    for item in playlist.items:
        song = songs.get(item.connector_track_identifier)
        if song is None:
            continue
        dates = (dated.get(song.id), _added_at(item.added_at))
        # A song that is there twice was last added at the later date.
        dated[song.id] = max((d for d in dates if d is not None), default=None)
    return dated


def _new_to_rules(
    rules: Sequence[PlaylistAssignment],
    handled: Mapping[UUID, Sequence[PlaylistAssignmentMember]],
    songs: Mapping[UUID, datetime | None],
) -> _NewSongs:
    """Compare the songs of a playlist with those that each of its rules handled."""
    new: dict[UUID, list[tuple[PlaylistAssignment, datetime | None]]] = {}
    for rule in rules:
        before = {member.track_id: member for member in handled.get(rule.id, ())}
        for song, added_at in songs.items():
            member = before.get(song)
            if member is None or member.was_added_again(added_at):
                new.setdefault(song, []).append((rule, added_at))
    return new


@define(frozen=True, slots=True)
class _Stored:
    """What one playlist changed."""

    rules: int
    rated: int
    tagged: int


@define(slots=True)
class ApplyPlaylistAssignmentsUseCase:
    """Reads the service's playlists that have a rule, and stores what each changes.

    Each playlist is read and stored on its own, so a run that ends early keeps what it
    did. Those that waited longest come first, so that each gets its turn.
    """

    processing: ConnectorPlaylistProcessingService = Factory(
        ConnectorPlaylistProcessingService
    )
    clock: Callable[[], float] = time.monotonic

    async def execute(
        self,
        command: ApplyPlaylistAssignmentsCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> ApplyPlaylistAssignmentsResult:
        """Apply the rules. Without a rule, the service is asked nothing.

        Raises:
            ConnectorActionRequiredError: If the service answers nothing before the
                user acts, such as with a new sign-in. The playlists before stay done.
        """
        emitter = progress_emitter or NullProgressEmitter()
        label = default_connector_catalog().describe(command.service).display_name
        began_at, limit = self.clock(), command.time_limit
        result = ApplyPlaylistAssignmentsResult()
        async with (
            uow,
            tracked_operation(emitter, f"Applying {label} playlist rules") as run,
        ):
            playlists = await self._playlists_with_rules(command, uow)
            if not playlists:
                return result
            skipped: list[RefreshFailure] = []
            for number, (playlist_id, identifier) in enumerate(playlists):
                if (
                    number
                    and limit is not None
                    and self.clock() - began_at >= limit.total_seconds()
                ):
                    result = evolve(result, playlists_left=len(playlists) - number)
                    break
                await emitter.emit_progress(
                    create_progress_event(
                        operation_id=run,
                        current=number,
                        total=len(playlists),
                        message=f"Reading playlist {number + 1} of {len(playlists)}",
                    )
                )
                try:
                    playlist = await self._read(command, identifier, uow)
                    if playlist is None:
                        await _say_unreadable(playlist_id, uow, user_id=command.user_id)
                        continue
                    done = await self._store(command, playlist_id, playlist, uow)
                except ConnectorActionRequiredError:
                    raise
                except Exception as error:
                    await uow.rollback()
                    logger.warning(
                        "Playlist skipped",
                        connector=command.service,
                        connector_playlist_identifier=identifier,
                        exc_info=True,
                    )
                    skipped.append(RefreshFailure(identifier, error))
                else:
                    result = evolve(
                        result,
                        preferences_applied=result.preferences_applied + done.rated,
                        tags_applied=result.tags_applied + done.tagged,
                        assignments_processed=result.assignments_processed + done.rules,
                    )
            result = evolve(result, skipped=skipped)
            logger.info(
                "Playlist rules applied",
                connector=command.service,
                rules=result.assignments_processed,
                playlists_skipped=len(skipped),
                playlists_left=result.playlists_left,
                preferences_applied=result.preferences_applied,
                tags_applied=result.tags_applied,
            )
            await complete_after_import(uow, user_id=command.user_id)
            return result

    @staticmethod
    async def _playlists_with_rules(
        command: ApplyPlaylistAssignmentsCommand, uow: UnitOfWorkProtocol
    ) -> list[tuple[UUID, ConnectorPlaylistIdentifier]]:
        """The service's playlists that have a rule, the longest unread one first."""
        read_at: dict[UUID, datetime] = {}
        for rule in await uow.get_playlist_assignment_repository().list_for_user(
            user_id=command.user_id
        ):
            playlist_id, ran_at = rule.connector_playlist_id, rule.last_run_at or _EVER
            read_at[playlist_id] = min(read_at.get(playlist_id, ran_at), ran_at)
        found = await uow.get_connector_playlist_repository().get_identifiers(
            command.service, list(read_at)
        )
        return [
            (playlist_id, ConnectorPlaylistIdentifier(identifier))
            for playlist_id, identifier in sorted(
                found.items(), key=lambda p: (read_at[p[0]], p[1])
            )
        ]

    async def _read(
        self,
        command: ApplyPlaylistAssignmentsCommand,
        identifier: ConnectorPlaylistIdentifier,
        uow: UnitOfWorkProtocol,
    ) -> ConnectorPlaylist | None:
        """Ask the service for a playlist, and store the songs that mixd lacks.

        Gives None if the playlist is deleted or empty, and nobody can say which.

        Raises:
            PlaylistTracksUnavailableError: If the service withholds its songs.
        """
        service, user_id = command.service, command.user_id
        # A write of mixd's own takes several steps, and is half done in between.
        playlists = uow.get_connector_playlist_repository()
        await playlists.lock_for_read(service, identifier, user_id=user_id)
        try:
            playlist = await fetch_connector_playlist(
                service, identifier, uow, user_id=user_id
            )
        except PlaylistAccessRefusedError:
            return None
        if playlist.maybe_empty:
            return None
        if not playlist.tracks_known:
            label = default_connector_catalog().describe(service).display_name
            raise PlaylistTracksUnavailableError(label, playlist.name)
        await refuse_what_shows_late(playlist, uow, user_id=user_id)
        _ = await playlists.upsert_model(playlist, user_id=user_id)
        _ = await self.processing.resolve_songs(playlist, uow, user_id=user_id)
        await commit_batch(uow)
        return playlist

    async def _store(
        self,
        command: ApplyPlaylistAssignmentsCommand,
        playlist_id: UUID,
        playlist: ConnectorPlaylist,
        uow: UnitOfWorkProtocol,
    ) -> _Stored:
        """Store what the playlist changes, in one transaction that asks no service.

        A song can be merged into another one meanwhile, and its id is gone then. So a
        transaction that fails is done once more, with the songs as they are now.
        """
        try:
            return await _handle_new_songs(command, playlist_id, playlist, uow)
        except Exception:
            await uow.rollback()
            logger.info(
                "Songs of a playlist read again",
                connector=command.service,
                connector_playlist_identifier=playlist.connector_playlist_identifier,
                exc_info=True,
            )
            return await _handle_new_songs(command, playlist_id, playlist, uow)


async def _say_unreadable(
    playlist_id: UUID, uow: UnitOfWorkProtocol, *, user_id: str
) -> None:
    await uow.get_playlist_assignment_repository().mark_unreadable(
        playlist_id, at=datetime.now(UTC), user_id=user_id
    )
    await commit_batch(uow)


async def _handle_new_songs(
    command: ApplyPlaylistAssignmentsCommand,
    playlist_id: UUID,
    playlist: ConnectorPlaylist,
    uow: UnitOfWorkProtocol,
) -> _Stored:
    """Rate and tag the songs that are new to a rule, and note that it handled them."""
    user_id, now = command.user_id, datetime.now(UTC)
    rule_repo = uow.get_playlist_assignment_repository()
    # Another run of the same rules waits here, and then finds the songs handled.
    rules = await rule_repo.list_for_connector_playlist(
        playlist_id, user_id=user_id, for_update=True
    )
    handled = await rule_repo.get_members_for_assignments(
        [rule.id for rule in rules], user_id=user_id
    )
    known = await uow.get_connector_repository().find_tracks_by_connectors(
        sorted({
            (command.service, i.connector_track_identifier) for i in playlist.items
        }),
        user_id=user_id,
    )
    songs = _dated_songs(playlist, {key[1]: song for key, song in known.items()})
    new = _new_to_rules(rules, handled, songs)

    rated = await _rate(new, uow, now, user_id=user_id)
    tagged = await _tag(new, uow, now, user_id=user_id)
    await rule_repo.record_run(
        [rule.id for rule in rules],
        [
            PlaylistAssignmentMember(
                user_id=user_id,
                assignment_id=rule.id,
                track_id=song,
                synced_at=now,
                added_at=added_at,
            )
            for song, signals in new.items()
            for rule, added_at in signals
        ],
        at=now,
        user_id=user_id,
    )
    checkpoints = uow.get_checkpoint_repository()
    checkpoint = await checkpoints.get_or_create_sync_checkpoint(
        user_id=user_id, service=command.service, entity_type="playlist_rules"
    )
    _ = await checkpoints.save_sync_checkpoint(checkpoint.with_update(now))
    await commit_batch(uow)
    return _Stored(len(rules), rated, tagged)


async def _rate(
    new: _NewSongs, uow: UnitOfWorkProtocol, now: datetime, *, user_id: str
) -> int:
    """Rate the new songs, except those that the user turned down since.

    A playlist has one rating rule at most. Without a date, a ``nah`` or ``skip`` by
    hand always stands. Gives how many songs were rated.
    """
    signals: dict[UUID, tuple[PreferenceState, datetime | None]] = {
        song: (rule.as_preference_state(), added_at)
        for song, rules in new.items()
        for rule, added_at in rules
        if rule.action_type == "set_preference"
    }
    repo = uow.get_preference_repository()
    rated = await repo.get_preferences(list(signals), user_id=user_id, for_update=True)
    desired: dict[UUID, tuple[PreferenceState | None, datetime]] = {
        song: (rating, added_at or now)
        for song, (rating, added_at) in signals.items()
        if not turned_down_since(rated.get(song), added_at or _EVER)
    }
    to_set, events = plan_preference_changes(
        desired,
        rated,
        user_id=user_id,
        source="playlist_assignment",
        new_signals=desired.keys(),
    )
    await repo.set_preferences(to_set, user_id=user_id)
    _ = await repo.add_events(events, user_id=user_id)
    return len(to_set)


async def _tag(
    new: _NewSongs, uow: UnitOfWorkProtocol, now: datetime, *, user_id: str
) -> int:
    """Tag the new songs. Gives how many tags were added."""
    repo = uow.get_tag_repository()
    added = await repo.add_tags(
        [
            TrackTag.create(
                user_id=user_id,
                track_id=song,
                raw_tag=rule.as_tag(),
                tagged_at=added_at or now,
                source="playlist_assignment",
            )
            for song, rules in new.items()
            for rule, added_at in rules
            if rule.action_type == "add_tag"
        ],
        user_id=user_id,
    )
    events = [
        TagEvent(
            user_id=user_id,
            track_id=tag.track_id,
            tag=tag.tag,
            action="add",
            source="playlist_assignment",
            tagged_at=tag.tagged_at,
        )
        for tag in added
    ]
    _ = await repo.add_events(events, user_id=user_id)
    return len(added)


async def run_apply_playlist_assignments(
    user_id: str,
    service: str,
    *,
    time_limit: timedelta | None = None,
    progress_emitter: ProgressEmitter | None = None,
) -> ApplyPlaylistAssignmentsResult:
    """Apply the user's rules for the playlists of a service."""
    from src.application.runner import execute_use_case

    command = ApplyPlaylistAssignmentsCommand(
        user_id=user_id, service=service, time_limit=time_limit
    )
    return await execute_use_case(
        lambda uow: ApplyPlaylistAssignmentsUseCase().execute(
            command, uow, progress_emitter
        ),
        user_id=user_id,
    )
