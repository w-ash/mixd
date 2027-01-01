"""Apply the playlist rules of one service: rate and tag the songs of its playlists.

A rule handles each song once, when the song appears in the playlist. What the user
changes afterwards stays, also a tag that they took off. A song that left its
playlists loses what the rules gave it, unless another rule still gives it. The rating
that the user gave it by hand before comes back.

A playlist that gives no answer, or not all of its songs, changes nothing. A song
that can still be in the playlist, because an entry doesn't say what it is, stays.
"""

from collections.abc import Collection, Mapping, Sequence, Set as AbstractSet
from datetime import UTC, datetime
from operator import itemgetter
from uuid import UUID

from attrs import Factory, define, field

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
    DatedRating,
    PlaylistAssignment,
    PlaylistAssignmentMember,
    plan_ratings_after_leaving,
)
from src.domain.entities.preference import (
    PREFERENCE_ORDER,
    PreferenceState,
    TrackPreference,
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
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    PlaylistTracksUnavailableError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# The songs of one playlist, each with the date when it was added. None: not said.
type _Songs = Mapping[UUID, datetime | None]


@define(frozen=True, slots=True)
class ApplyPlaylistAssignmentsCommand:
    """Whose rules to apply, and for the playlists of which service."""

    user_id: str
    service: str


@define(frozen=True, slots=True)
class ApplyPlaylistAssignmentsResult:
    preferences_applied: int = 0
    preferences_cleared: int = 0
    tags_applied: int = 0
    tags_cleared: int = 0
    assignments_processed: int = 0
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
    metrics.add("tags_cleared", result.tags_cleared, "Tags Taken Back")
    metrics.add("preferences_applied", result.preferences_applied, "Songs Rated")
    metrics.add("preferences_cleared", result.preferences_cleared, "Ratings Taken Back")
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


@define(frozen=True, slots=True)
class _Playlist:
    """A playlist with a rule."""

    id: UUID
    identifier: ConnectorPlaylistIdentifier
    # The songs that its rules have handled and last found in it.
    handled: AbstractSet[UUID]


def _added_at(raw: str | None) -> datetime | None:
    """The date of an entry, if the service gives one that can be read."""
    if raw is None:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@define(slots=True)
class _Changes:
    """What came to the playlists since the last run, and what left them."""

    # Of each new song: the rule, and the date in its playlist.
    new: dict[UUID, list[tuple[PlaylistAssignment, datetime | None]]] = field(
        factory=dict
    )
    left: dict[UUID, list[PlaylistAssignment]] = field(factory=dict)
    # Of each song: the rules that hold it now, with the date when they handled it.
    held: dict[UUID, list[tuple[PlaylistAssignment, datetime]]] = field(factory=dict)
    joined: list[PlaylistAssignmentMember] = field(factory=list)
    gone: list[PlaylistAssignmentMember] = field(factory=list)


def _compare(
    rules: Sequence[PlaylistAssignment],
    members: Mapping[UUID, Sequence[PlaylistAssignmentMember]],
    found: Mapping[UUID, _Songs],
    now: datetime,
) -> _Changes:
    """Compare what each rule handled before with what its playlist holds now.

    A rule whose playlist wasn't read still holds what it held. One that is only for
    songs added later takes what its first read finds for handled.
    """
    changes = _Changes()
    for rule in rules:
        before = {m.track_id: m for m in members.get(rule.id, ())}
        songs = found.get(rule.connector_playlist_id)
        kept = before
        if songs is not None:
            leaves_songs = rule.only_songs_added_later and rule.last_run_at is None
            kept = {t: m for t, m in before.items() if t in songs}
            for track_id in songs.keys() - before.keys():
                member = PlaylistAssignmentMember(
                    user_id=rule.user_id,
                    assignment_id=rule.id,
                    track_id=track_id,
                    synced_at=now,
                )
                changes.joined.append(member)
                if not leaves_songs:
                    changes.new.setdefault(track_id, []).append((
                        rule,
                        songs[track_id],
                    ))
                kept[track_id] = member
            for track_id in before.keys() - songs.keys():
                changes.gone.append(before[track_id])
                changes.left.setdefault(track_id, []).append(rule)
        for track_id, member in kept.items():
            changes.held.setdefault(track_id, []).append((rule, member.synced_at))
    return changes


def _strongest(ratings: Collection[DatedRating]) -> DatedRating | None:
    return max(ratings, key=lambda r: PREFERENCE_ORDER[r[0]], default=None)


def _new_rating(
    signals: Sequence[tuple[PlaylistAssignment, datetime | None]],
    rated: TrackPreference | None,
    now: datetime,
) -> DatedRating | None:
    """The strongest rating that the playlists give a new song.

    A ``nah`` or ``skip`` that the user gave since the song was added stands. An entry
    without a date was added after the rule's last run. On its first run nobody can
    say when, so the user's own rating stands too.
    """
    ratings: list[DatedRating] = []
    for rule, added_at in signals:
        if rule.action_type != "set_preference":
            continue
        since = added_at or rule.last_run_at or datetime.min.replace(tzinfo=UTC)
        if not turned_down_since(rated, since):
            ratings.append((rule.as_preference_state(), added_at or now))
    return _strongest(ratings)


async def _still_there(
    missing: AbstractSet[UUID],
    playlist: ConnectorPlaylist,
    matched: AbstractSet[str],
    uow: UnitOfWorkProtocol,
) -> list[UUID]:
    """The handled songs that no entry matches, but that can be in the playlist.

    A service can show a song that has left its catalog under another id, with only
    its name. An entry without a name can be any song, so then none of them is gone.
    """
    unmatched = [
        item
        for item in playlist.items
        if item.connector_track_identifier not in matched
    ]
    unreadable = playlist.entry_count > len(playlist.items)
    if not missing or not (unmatched or unreadable):
        return []
    if unreadable or any(item.title is None for item in unmatched):
        return list(missing)
    names = {(item.title or "").strip().casefold() for item in unmatched}
    songs = await uow.get_track_repository().find_tracks_by_ids(list(missing))
    return [i for i, song in songs.items() if song.title.strip().casefold() in names]


@define(slots=True)
class ApplyPlaylistAssignmentsUseCase:
    """Reads the service's playlists that have a rule, then stores what they change.

    Each playlist is read and committed on its own, with its new songs. The rules of
    all services are then compared in one short transaction that asks no service.
    """

    processing: ConnectorPlaylistProcessingService = Factory(
        ConnectorPlaylistProcessingService
    )

    async def execute(
        self,
        command: ApplyPlaylistAssignmentsCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> ApplyPlaylistAssignmentsResult:
        """Apply the rules. Without a rule, the service is asked nothing.

        Raises:
            ConnectorActionRequiredError: If the service answers nothing before the
                user acts, such as with a new sign-in. Nothing has changed then.
        """
        emitter = progress_emitter or NullProgressEmitter()
        label = default_connector_catalog().describe(command.service).display_name
        async with (
            uow,
            tracked_operation(emitter, f"Applying {label} playlist rules") as run,
        ):
            playlists = await self._playlists_with_rules(command, uow)
            if not playlists:
                return ApplyPlaylistAssignmentsResult()
            found: dict[UUID, _Songs] = {}
            skipped: list[RefreshFailure] = []
            for number, playlist in enumerate(playlists):
                await emitter.emit_progress(
                    create_progress_event(
                        operation_id=run,
                        current=number,
                        total=len(playlists),
                        message=f"Reading playlist {number + 1} of {len(playlists)}",
                    )
                )
                try:
                    found[playlist.id] = await self._read(command, playlist, uow)
                except ConnectorActionRequiredError:
                    raise
                except Exception as error:
                    await uow.rollback()
                    logger.warning(
                        "Playlist skipped",
                        connector=command.service,
                        connector_playlist_identifier=playlist.identifier,
                        exc_info=True,
                    )
                    skipped.append(RefreshFailure(playlist.identifier, error))
            result = await self._apply(command, uow, found, skipped)
            await complete_after_import(uow, user_id=command.user_id)
            return result

    @staticmethod
    async def _playlists_with_rules(
        command: ApplyPlaylistAssignmentsCommand, uow: UnitOfWorkProtocol
    ) -> list[_Playlist]:
        """The service's playlists that have a rule, in one order for every run."""
        rule_repo = uow.get_playlist_assignment_repository()
        rules = await rule_repo.list_for_user(user_id=command.user_id)
        members = await rule_repo.get_members_for_assignments(
            [rule.id for rule in rules], user_id=command.user_id
        )
        handled: dict[UUID, set[UUID]] = {}
        for rule in rules:
            handled.setdefault(rule.connector_playlist_id, set()).update(
                m.track_id for m in members.get(rule.id, ())
            )
        found = await uow.get_connector_playlist_repository().get_identifiers(
            command.service, list({rule.connector_playlist_id for rule in rules})
        )
        return [
            _Playlist(
                playlist_id,
                ConnectorPlaylistIdentifier(identifier),
                handled=handled[playlist_id],
            )
            for playlist_id, identifier in sorted(found.items(), key=itemgetter(1))
        ]

    async def _read(
        self,
        command: ApplyPlaylistAssignmentsCommand,
        listed: _Playlist,
        uow: UnitOfWorkProtocol,
    ) -> _Songs:
        """Ask the service for a playlist, and store the songs that mixd lacks.

        Raises:
            Exception: If the answer can't tell which songs left the playlist.
        """
        service, user_id = command.service, command.user_id
        # A write of mixd's own takes several steps, and is half done in between.
        playlists = uow.get_connector_playlist_repository()
        await playlists.lock_for_read(service, listed.identifier, user_id=user_id)
        playlist = await fetch_connector_playlist(
            service, listed.identifier, uow, user_id=user_id
        )
        if not playlist.tracks_known:
            if playlist.maybe_empty and not listed.handled:
                return {}
            label = default_connector_catalog().describe(service).display_name
            raise PlaylistTracksUnavailableError(label, playlist.name)
        await refuse_what_shows_late(playlist, uow, user_id=user_id)
        _ = await playlists.upsert_model(playlist, user_id=user_id)
        tracks = await self.processing.resolve_songs(playlist, uow, user_id=user_id)
        await commit_batch(uow)

        songs: dict[UUID, datetime | None] = {}
        for item in playlist.items:
            track = tracks.get(item.connector_track_identifier)
            if track is None:
                continue
            dates = (songs.get(track.id), _added_at(item.added_at))
            # A song that is there twice was last added at the later date.
            songs[track.id] = max((d for d in dates if d is not None), default=None)
        missing = listed.handled - songs.keys()
        for track_id in await _still_there(missing, playlist, tracks.keys(), uow):
            songs[track_id] = None
        return songs

    async def _apply(
        self,
        command: ApplyPlaylistAssignmentsCommand,
        uow: UnitOfWorkProtocol,
        found: Mapping[UUID, _Songs],
        skipped: Sequence[RefreshFailure],
    ) -> ApplyPlaylistAssignmentsResult:
        """Compare and store, against every rule of the user, on any service."""
        user_id, now = command.user_id, datetime.now(UTC)
        rule_repo = uow.get_playlist_assignment_repository()
        rules = await rule_repo.list_for_user(user_id=user_id, for_update=True)
        members = await rule_repo.get_members_for_assignments(
            [rule.id for rule in rules], user_id=user_id
        )
        changes = _compare(rules, members, found, now)
        rated, unrated = await _store_ratings(changes, uow, now, user_id=user_id)
        tagged, untagged = await _store_tags(changes, uow, now, user_id=user_id)
        ran = [rule.id for rule in rules if rule.connector_playlist_id in found]
        await rule_repo.record_run(
            ran, joined=changes.joined, left=changes.gone, at=now, user_id=user_id
        )
        if found:
            checkpoints = uow.get_checkpoint_repository()
            checkpoint = await checkpoints.get_or_create_sync_checkpoint(
                user_id=user_id, service=command.service, entity_type="playlist_rules"
            )
            _ = await checkpoints.save_sync_checkpoint(checkpoint.with_update(now))
        await uow.commit()

        result = ApplyPlaylistAssignmentsResult(
            preferences_applied=rated,
            preferences_cleared=unrated,
            tags_applied=tagged,
            tags_cleared=untagged,
            assignments_processed=len(ran),
            skipped=skipped,
        )
        logger.info(
            "Playlist rules applied",
            connector=command.service,
            rules=len(ran),
            playlists_skipped=len(skipped),
            songs_joined=len(changes.joined),
            songs_left=len(changes.gone),
            preferences_applied=rated,
            preferences_cleared=unrated,
            tags_applied=tagged,
            tags_cleared=untagged,
        )
        return result


async def _store_ratings(
    changes: _Changes, uow: UnitOfWorkProtocol, now: datetime, *, user_id: str
) -> tuple[int, int]:
    """Rate the new songs, then settle the ratings of those that left.

    Gives how many songs were rated, and how many lost the rating of a rule.
    """
    repo = uow.get_preference_repository()
    current = await repo.get_preferences(
        list(changes.new.keys() | changes.left.keys()),
        user_id=user_id,
        for_update=True,
    )
    desired: dict[UUID, tuple[PreferenceState | None, datetime]] = {}
    for track_id, signals in changes.new.items():
        rating = _new_rating(signals, current.get(track_id), now)
        if rating is not None:
            desired[track_id] = rating
    given, events = plan_preference_changes(
        desired,
        current,
        user_id=user_id,
        source="playlist_assignment",
        new_signals=desired.keys(),
    )

    left: dict[UUID, set[PreferenceState]] = {
        track_id: {
            r.as_preference_state() for r in rules if r.action_type == "set_preference"
        }
        for track_id, rules in changes.left.items()
    }
    held = {
        track_id: best
        for track_id in left
        if (
            best := _strongest([
                (rule.as_preference_state(), at)
                for rule, at in changes.held.get(track_id, ())
                if rule.action_type == "set_preference"
            ])
        )
    }
    by_hand = await repo.get_last_by_hand(list(left), user_id=user_id)
    settled, settled_events = plan_ratings_after_leaving(
        left,
        {**current, **{p.track_id: p for p in given}},
        held=held,
        by_hand={
            track_id: (event.new_state, event.preferred_at)
            for track_id, event in by_hand.items()
            if event.new_state is not None
        },
        liked=await _worth_of_likes(list(left), uow, now, user_id=user_id),
        user_id=user_id,
        now=now,
    )

    # A song that left one playlist for another can be in both lists.
    ratings = {p.track_id: p for p in [*given, *settled]}
    unrated = [e.track_id for e in settled_events if e.new_state is None]
    await repo.set_preferences(list(ratings.values()), user_id=user_id)
    _ = await repo.remove_preferences(
        unrated, user_id=user_id, source="playlist_assignment"
    )
    _ = await repo.add_events([*events, *settled_events], user_id=user_id)
    return len(given), len(settled_events)


async def _worth_of_likes(
    track_ids: list[UUID], uow: UnitOfWorkProtocol, now: datetime, *, user_id: str
) -> dict[UUID, DatedRating]:
    """What the likes of each song say about it: the strongest, with its date."""
    worth: dict[str, PreferenceState] = {
        service.name: service.likes.means
        for service in default_connector_catalog().list_descriptors()
        if service.likes is not None
        and not service.capabilities.isdisjoint({"likes_import", "likes_check"})
    }
    likes = await uow.get_like_repository().get_likes(
        track_ids, list(worth), user_id=user_id
    )
    ratings: dict[UUID, list[DatedRating]] = {}
    for like in likes:
        ratings.setdefault(like.track_id, []).append((
            worth[like.service],
            like.liked_at or now,
        ))
    return {
        track_id: best
        for track_id, all_ in ratings.items()
        if (best := _strongest(all_))
    }


async def _store_tags(
    changes: _Changes, uow: UnitOfWorkProtocol, now: datetime, *, user_id: str
) -> tuple[int, int]:
    """Tag the new songs, and take back the tags that no rule gives any more.

    Gives how many tags came and went.
    """
    repo = uow.get_tag_repository()
    added = await repo.add_tags(
        [
            TrackTag.create(
                user_id=user_id,
                track_id=track_id,
                raw_tag=rule.as_tag(),
                tagged_at=added_at or now,
                source="playlist_assignment",
            )
            for track_id, signals in changes.new.items()
            for rule, added_at in signals
            if rule.action_type == "add_tag"
        ],
        user_id=user_id,
    )
    unclaimed = {
        (track_id, rule.as_tag())
        for track_id, rules in changes.left.items()
        for rule in rules
        if rule.action_type == "add_tag"
    } - {
        (track_id, rule.as_tag())
        for track_id in changes.left
        for rule, _ in changes.held.get(track_id, ())
        if rule.action_type == "add_tag"
    }
    removed = await repo.remove_tags(
        sorted(unclaimed), user_id=user_id, source="playlist_assignment"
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
    ] + [
        TagEvent(
            user_id=user_id,
            track_id=track_id,
            tag=tag,
            action="remove",
            source="playlist_assignment",
            tagged_at=now,
        )
        for track_id, tag in removed
    ]
    _ = await repo.add_events(events, user_id=user_id)
    return len(added), len(removed)


async def run_apply_playlist_assignments(
    user_id: str, service: str, progress_emitter: ProgressEmitter | None = None
) -> ApplyPlaylistAssignmentsResult:
    """Apply the user's rules for the playlists of a service."""
    from src.application.runner import execute_use_case

    command = ApplyPlaylistAssignmentsCommand(user_id=user_id, service=service)
    return await execute_use_case(
        lambda uow: ApplyPlaylistAssignmentsUseCase().execute(
            command, uow, progress_emitter
        ),
        user_id=user_id,
    )
