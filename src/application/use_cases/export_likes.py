"""Make the likes on a service follow the user's ratings.

Works for any connector that declares ``likes_export``. The songs from the user's
setting up get a like (``_shared/like_means.py``). A like is taken back only where the
user rated the song lower by hand, which marks it; nothing else takes one back.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import batched
import random
import time
from typing import Final
from uuid import UUID

from attrs import Factory, define

from src.application.connector_protocols import LikesWriter
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_catalog import descriptors_with
from src.application.use_cases._shared.connector_resolver import (
    resolve_likes_reader,
    resolve_likes_writer,
)
from src.application.use_cases._shared.like_means import liked_ratings
from src.application.use_cases._shared.service_ids import (
    SongsOnService,
    with_service_ids,
)
from src.config import get_logger, settings
from src.domain.entities import OperationResult, Track
from src.domain.entities.connector import ConnectorDescriptor
from src.domain.entities.likes import LikeResult, LikeToRemove, RemovalResult
from src.domain.entities.preference import PreferenceState
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ConnectorAuthRequiredError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# When so many likes fail one after the other, the service is not taking any.
_GIVE_UP_AFTER: Final = 10


@define(frozen=True, slots=True)
class ExportLikesCommand:
    """Whose likes to send, and where to."""

    user_id: str
    connector: str
    # The most likes to bring there. None: all that are not there yet. It doesn't
    # count those that are taken back, so with 0 the export only takes back.
    max_exports: int | None = None
    # Begin no batch after so long. None: send them all.
    time_limit: timedelta | None = None


@define(slots=True)
class _Tally:
    """What an export has done so far."""

    taken_back: int = 0
    not_taken_back: int = 0
    exported: int = 0
    unsendable: int = 0
    # Why each like failed, to send and to take back.
    errors: list[str] = Factory(list[str])
    removal_errors: list[str] = Factory(list[str])


@define(slots=True)
class _Export:
    """One run, for one user and one service."""

    command: ExportLikesCommand
    uow: UnitOfWorkProtocol
    service: ConnectorDescriptor
    writer: LikesWriter
    # The ratings that mixd likes there.
    ratings: tuple[PreferenceState, ...]
    emitter: ProgressEmitter
    operation_id: str
    is_time_up: Callable[[], bool]
    tally: _Tally = Factory(_Tally)

    @property
    def by_id(self) -> bool:
        return self.service.likes is not None and self.service.likes.by_id

    async def say(self, message: str, total: int) -> None:
        await self.emitter.emit_progress(
            create_progress_event(
                self.operation_id,
                current=self.tally.exported,
                total=total,
                message=message,
            )
        )


@define(slots=True)
class ExportLikesUseCase:
    """Takes back the marked likes, then sends the ones that the service lacks.

    A like that came from the service, or that was sent before, is on record there
    and is not sent. One that fails has no such record, so the next export sends it
    again. So does one that the service can't be told about: it never gets there, and
    is counted apart, because the user can do nothing about it. For a service that
    wants its own id of a song, the export looks that id up first.

    A like that got there counts for the limit, and so does one without an answer,
    because it can be there. One that is taken back doesn't. The export ends early when
    the service takes none any more. A request that fails counts once toward that,
    however many songs it was for. It also ends when its time is up. What is left waits
    for the next one.

    A long export asks for the rating of each batch again before it sends it, because
    the user can change their mind meanwhile. A sent like is stored with the date of
    the rating.
    """

    clock: Callable[[], float] = time.monotonic

    async def execute(
        self,
        command: ExportLikesCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> OperationResult:
        """Export the likes. Each batch is committed on its own.

        Raises:
            ValueError: If the connector takes no likes.
            ConnectorActionRequiredError: If the user has to connect again first.
        """
        emitter = progress_emitter or NullProgressEmitter()
        began_at, limit = self.clock(), command.time_limit

        def _is_time_up() -> bool:
            return (
                limit is not None and self.clock() - began_at >= limit.total_seconds()
            )

        async with uow:
            service = uow.get_service_connector_provider().describe(command.connector)
            await _require_permission(service, uow, user_id=command.user_id)
            async with tracked_operation(
                emitter, f"Exporting Likes to {service.display_name}"
            ) as operation_id:
                writer = resolve_likes_writer(service.name, uow)
                ratings = await liked_ratings(uow, user_id=command.user_id)
                run = _Export(
                    command,
                    uow,
                    service,
                    writer,
                    ratings[service.name],
                    emitter,
                    operation_id,
                    _is_time_up,
                )
                await _take_back(run)
                return await _send_missing(run)


async def _require_permission(
    service: ConnectorDescriptor, uow: UnitOfWorkProtocol, *, user_id: str
) -> None:
    """Refuse the run if the sign-in lacks the permission to change likes.

    An earlier sign-in can lack it. A schedule and the CLI ask nobody before, and the
    service would only say that it refuses each like.
    """
    connection = await uow.get_connection_provider().connection(
        service.name, user_id, "likes_export"
    )
    if connection.state == "scope_missing":
        raise ConnectorAuthRequiredError(
            service.name,
            "scope_missing",
            label=service.display_name,
            missing_scopes=connection.missing_scopes,
        )


async def _take_back(run: _Export) -> None:
    """Remove the marked likes at the service, and note that here.

    A like that fails keeps its mark, so the next export tries again.
    """
    uow, service, user_id = run.uow, run.service.name, run.command.user_id
    like_repo = uow.get_like_repository()
    connectors = uow.get_connector_repository()
    marked = await like_repo.get_likes_to_take_back(
        service, run.ratings, by_id=run.by_id, user_id=user_id
    )
    if not marked:
        return
    try:
        liked_again = await _liked_again(run, marked)
    except ConnectorActionRequiredError:
        raise
    except Exception as e:
        logger.exception("The latest likes can't be read, so none is taken back")
        run.tally.removal_errors += [str(e) or type(e).__name__] * len(marked)
        return
    waiting = [song for song in marked if song not in liked_again]
    # Else the ones that fail each time could come first each time, and hide the rest.
    random.shuffle(waiting)
    failed_in_a_row = 0
    size = settings.api.for_connector(service).batch_size
    for batch in batched(waiting, size, strict=False):
        if failed_in_a_row >= _GIVE_UP_AFTER or run.is_time_up():
            break
        await run.say("Taking likes back...", len(waiting))
        # The user can have changed the rating back since.
        still_marked = await like_repo.get_likes_to_take_back(
            service, run.ratings, by_id=run.by_id, user_id=user_id, track_ids=batch
        )
        songs = await uow.get_track_repository().find_tracks_by_ids(still_marked)
        ids = await connectors.get_identifiers_on(service, list(songs), user_id=user_id)
        likes = [
            LikeToRemove(song, ids.get(song_id, ())) for song_id, song in songs.items()
        ]
        answers = await _remove(run.writer, likes)
        removed = [like.song.id for like, r in answers if r.outcome == "removed"]
        await like_repo.mark_taken_back(
            [(song, service) for song in removed], user_id=user_id
        )
        await commit_batch(uow)
        run.tally.taken_back += len(removed)
        run.tally.not_taken_back += sum(r.outcome == "unsendable" for _, r in answers)
        run.tally.removal_errors += [
            r.error for _, r in answers if r.outcome == "failed"
        ]
        failed_in_a_row = _failures_in_a_row(
            failed_in_a_row,
            [(r.outcome, r.shares_request) for _, r in answers],
            done="removed",
        )


async def _liked_again(run: _Export, marked: Sequence[UUID]) -> set[UUID]:
    """The marked songs that the user liked there again after they turned them down.

    The next import of likes reads that as a new like. Only a service that dates its
    likes can say this. If it doesn't answer, no like is taken back.
    """
    traits = run.service.likes
    if (
        "likes_import" not in run.service.capabilities
        or traits is None
        or not traits.newest_first
    ):
        return set()
    service, user_id = run.service.name, run.command.user_id
    records = await run.uow.get_like_repository().get_records(
        marked, service, user_id=user_id
    )
    asked_at = {
        song: record.removal_asked_at
        for song, record in records.items()
        if record.removal_asked_at
    }
    ids = await run.uow.get_connector_repository().get_identifiers_on(
        service, marked, user_id=user_id
    )
    song_of = {i: song for song, known in ids.items() for i in known}
    oldest = min(asked_at.values(), default=None)
    reader = resolve_likes_reader(service, run.uow)
    again: set[UUID] = set()
    cursor: str | None = None
    while oldest is not None:
        page = await reader.get_likes(cursor)
        for like in page.songs:
            song = song_of.get(like.song.connector_track_identifier)
            if song is None or like.liked_at is None or song not in asked_at:
                continue
            if like.liked_at > asked_at[song]:
                again.add(song)
        cursor = page.cursor
        dates = [like.liked_at for like in page.songs if like.liked_at]
        if cursor is None or (dates and min(dates) < oldest):
            break
    return again


async def _send_missing(run: _Export) -> OperationResult:
    """Like the songs that the service lacks, and give the result of the whole run."""
    uow, service, user_id, tally = (
        run.uow,
        run.service.name,
        run.command.user_id,
        run.tally,
    )
    like_repo, preferences = uow.get_like_repository(), uow.get_preference_repository()
    unsent = await like_repo.get_unsynced_likes(service, run.ratings, user_id=user_id)
    counts = await preferences.count_by_state(user_id=user_id)
    waiting = list(unsent)
    # Else the ones that fail each time could come first each time, and hide the rest.
    random.shuffle(waiting)
    limit = run.command.max_exports
    goal = len(waiting) if limit is None else min(len(waiting), limit)

    # ``placed`` counts what is there, and what can be there.
    placed = tried = failed_in_a_row = 0
    batch_size = settings.api.for_connector(service).batch_size
    while (
        placed < goal
        and tried < len(waiting)
        and failed_in_a_row < _GIVE_UP_AFTER
        and not run.is_time_up()
    ):
        await run.say(
            f"Sending likes, {tally.exported} of {goal} are there...", total=goal
        )
        room = goal - placed
        # A lookup costs the same for a full batch, whatever is sent of it.
        size = batch_size if run.by_id else min(batch_size, room)
        batch = waiting[tried : tried + size]
        tried += len(batch)
        rated = await preferences.get_preferences(batch, user_id=user_id)
        liked_at = {
            song: rated[song].preferred_at
            for song in batch
            if song in rated and rated[song].state in run.ratings
        }
        stored = await uow.get_track_repository().find_tracks_by_ids(list(liked_at))
        there = SongsOnService(list(stored.values()), {})
        songs = there.songs
        if run.by_id:
            there = await with_service_ids(
                songs, service, run.writer, uow, user_id=user_id
            )
            songs, over = _within(room, there, service)
            # They have their id now, and take the place of a like that fails.
            waiting[tried:tried] = over
        answers = await _send(run.writer, songs)
        taken = [song.id for song, result in answers if result.outcome == "liked"]
        failed = [r.error for _, r in answers if r.outcome == "failed"]
        tally.unsendable += len(answers) - len(taken) - len(failed)
        tally.errors += [*there.unanswered.values(), *failed]
        tally.exported += len(taken)
        placed += len(taken) + sum(r.may_be_there for _, r in answers)
        await _store_sent(run, {song: liked_at[song] for song in taken})
        await commit_batch(uow)
        failed_in_a_row = _failures_in_a_row(
            failed_in_a_row + bool(there.unanswered),
            [(r.outcome, r.shares_request) for _, r in answers],
            done="liked",
        )

    checkpoints = uow.get_checkpoint_repository()
    checkpoint = await checkpoints.get_or_create_sync_checkpoint(
        user_id=user_id, service=service, entity_type="likes_export"
    )
    _ = await checkpoints.save_sync_checkpoint(
        checkpoint.with_update(timestamp=datetime.now(UTC))
    )
    await uow.commit()
    logger.info(
        "Likes export finished",
        connector=service,
        taken_back=tally.taken_back,
        exported=tally.exported,
        errors=len(tally.errors) + len(tally.removal_errors),
        unsendable=tally.unsendable,
        waiting=len(waiting) - tried,
    )
    return _summary(
        f"{run.service.display_name} Likes Export",
        tally,
        waiting=len(waiting) - tried,
        already_there=sum(counts.get(state, 0) for state in run.ratings) - len(unsent),
        candidates=len(unsent),
    )


async def _store_sent(run: _Export, liked_at: Mapping[UUID, datetime]) -> None:
    """Put the likes that got there on record.

    The user can turn a song down while its like is on the way. There was no like to
    mark then, so it is marked here. The mark is dated now, because the service dates
    the like that mixd just sent, and that one is no new like of the user.
    """
    service, user_id = run.service.name, run.command.user_id
    like_repo = run.uow.get_like_repository()
    rated = await run.uow.get_preference_repository().get_preferences(
        list(liked_at), user_id=user_id, for_update=True
    )
    _ = await like_repo.save_track_likes_batch(
        [(song, service, at) for song, at in liked_at.items()], user_id=user_id
    )
    now = datetime.now(UTC)
    await like_repo.ask_removals(
        [
            (song, service, now)
            for song, rating in rated.items()
            if rating.source == "manual" and rating.state not in run.ratings
        ],
        user_id=user_id,
    )


def _failures_in_a_row(
    before: int, outcomes: Iterable[tuple[str, bool]], *, done: str
) -> int:
    """Go on counting. Songs that failed with one request count once."""
    count = before
    shared_failure_counted = False
    for outcome, shares_request in outcomes:
        if outcome == done:
            count = 0
        elif outcome == "failed":
            count += not (shares_request and shared_failure_counted)
            shared_failure_counted |= shares_request
    return count


async def count_exports(
    services: Sequence[str], uow: UnitOfWorkProtocol, *, user_id: str
) -> tuple[dict[str, int], dict[str, int]]:
    """What an export to each service would do now, as far as mixd knows.

    Gives how many likes it would send, and how many it would take back.
    """
    if not services:
        return {}, {}
    takers = descriptors_with("likes_export")
    by_id = {t.name for t in takers if t.likes is not None and t.likes.by_id}
    liked = await liked_ratings(uow, user_id=user_id)
    ratings = {service: liked[service] for service in services}
    like_repo = uow.get_like_repository()
    to_send = await like_repo.count_likes_to_send(
        ratings,
        by_id=by_id,
        needs_isrc={t.name for t in takers if t.needs_isrc},
        user_id=user_id,
    )
    to_take_back = await like_repo.count_likes_to_take_back(
        ratings, by_id=by_id, user_id=user_id
    )
    return to_send, to_take_back


def _within(
    room: int, found: SongsOnService, service: str
) -> tuple[list[Track], list[UUID]]:
    """The songs to tell the service about now, and those that go over the limit.

    A song without an id takes no place: the service gets no like for it.
    """
    answered = [song for song in found.songs if song.id not in found.unanswered]
    ready = [s.id for s in answered if service in s.connector_track_identifiers]
    over = ready[room:]
    return [song for song in answered if song.id not in over], over


async def _send(
    writer: LikesWriter, songs: Sequence[Track]
) -> list[tuple[Track, LikeResult]]:
    """Send one batch. If it fails as a whole, each of its songs has failed."""
    if not songs:
        return []
    try:
        return list(zip(songs, await writer.add_likes(songs), strict=True))
    except ConnectorActionRequiredError:
        # The service refuses every other batch too, and the user has to act.
        raise
    except Exception as e:
        logger.exception("Sending a batch of likes failed")
        failed = LikeResult("failed", str(e) or type(e).__name__, may_be_there=True)
        return [(song, failed) for song in songs]


async def _remove(
    writer: LikesWriter, likes: Sequence[LikeToRemove]
) -> list[tuple[LikeToRemove, RemovalResult]]:
    """Take one batch back. If it fails as a whole, each of its songs has failed."""
    if not likes:
        return []
    try:
        return list(zip(likes, await writer.remove_likes(likes), strict=True))
    except ConnectorActionRequiredError:
        raise
    except Exception as e:
        logger.exception("Taking back a batch of likes failed")
        failed = RemovalResult("failed", str(e) or type(e).__name__)
        return [(like, failed) for like in likes]


def _summary(
    name: str, tally: _Tally, *, waiting: int, already_there: int, candidates: int
) -> OperationResult:
    result = OperationResult(operation_name=name)
    metrics = result.summary_metrics
    exported, errors = tally.exported, tally.errors
    attempted = exported + len(errors)
    metrics.add("exported", exported, "Exported", significance=1)
    if tally.taken_back:
        metrics.add("taken_back", tally.taken_back, "Taken Back", significance=1)
    if tally.unsendable:
        metrics.add("unsendable", tally.unsendable, "Can't Be Sent", significance=2)
    if tally.not_taken_back:
        metrics.add(
            "not_taken_back",
            tally.not_taken_back,
            "Can't Be Taken Back",
            significance=2,
        )
    if waiting:
        metrics.add("waiting", waiting, "Still Waiting", significance=3)
    if already_there > 0:
        metrics.add("already_liked", already_there, "Already Liked ✅", significance=4)
    # The log of runs and the failure message read the reason from here.
    reasons: list[str] = []
    if errors:
        reasons.append(
            f"{len(errors)} of {attempted} likes failed to export (e.g. {errors[0]})"
        )
    if tally.removal_errors:
        reasons.append(
            f"{len(tally.removal_errors)} of"
            f" {tally.taken_back + len(tally.removal_errors)} likes could not be taken back"
            f" (e.g. {tally.removal_errors[0]})"
        )
    if reasons:
        failures = len(errors) + len(tally.removal_errors)
        metrics.add("errors", failures, "Errors", significance=5)
        result.metadata["error"] = "; ".join(reasons)
    metrics.add("candidates", candidates, "Candidates", significance=6)
    if attempted:
        metrics.add(
            "success_rate",
            exported / attempted * 100,
            "Success Rate",
            format="percent",
            significance=7,
        )
    return result


async def run_likes_export(
    user_id: str,
    *,
    connector: str,
    max_exports: int | None = None,
    time_limit: timedelta | None = None,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Make the likes on a connector follow the user's ratings."""
    from src.application.runner import execute_use_case

    command = ExportLikesCommand(
        user_id=user_id,
        connector=connector,
        max_exports=max_exports,
        time_limit=time_limit,
    )
    return await execute_use_case(
        lambda uow: ExportLikesUseCase().execute(command, uow, progress_emitter),
        user_id=user_id,
    )
