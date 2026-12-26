"""Like on a service the songs that the user likes in mixd.

Works for any connector that declares ``likes_export``. Likes are only added: a
like that the user takes back here stays there.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
import random
import time
from typing import Final
from uuid import UUID

from attrs import define

from src.application.connector_protocols import LikesWriter
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_catalog import descriptors_with
from src.application.use_cases._shared.connector_resolver import resolve_likes_writer
from src.application.use_cases._shared.service_ids import (
    SongsOnService,
    with_service_ids,
)
from src.config import get_logger, settings
from src.domain.entities import OperationResult, Track
from src.domain.entities.likes import LikeResult
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.exceptions import ConnectorActionRequiredError
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# When so many likes fail one after the other, the service is not taking any.
_GIVE_UP_AFTER: Final = 10


@define(frozen=True, slots=True)
class ExportLikesCommand:
    """Whose likes to send, and where to."""

    user_id: str
    connector: str
    # The most likes to bring there. None: all that are not there yet.
    max_exports: int | None = None
    # Begin no batch after so long. None: send them all.
    time_limit: timedelta | None = None


@define(slots=True)
class ExportLikesUseCase:
    """Sends the likes that a service doesn't have yet, batch by batch.

    A like that came from the service, or that was sent before, is on record there
    and is not sent. One that fails has no such record, so the next export sends it
    again. So does one that the service can't be told about: it never gets there, and
    is counted apart, because the user can do nothing about it. For a service that
    wants its own id of a song, the export looks that id up first.

    A like that got there counts for the limit, and so does one without an answer,
    because it can be there. The export ends early when the service takes none any
    more. A request that fails counts once toward that, however many songs it was for.
    It also ends when its time is up. The likes that are left wait for the next one.

    A sent like is stored with the date of the like in mixd.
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
            ConnectorActionRequiredError: If the user has to sign in again first.
        """
        emitter = progress_emitter or NullProgressEmitter()
        async with uow:
            service = uow.get_service_connector_provider().describe(command.connector)
            traits = service.likes
            async with tracked_operation(
                emitter, f"Exporting Likes to {service.display_name}"
            ) as operation_id:
                return await self._export(
                    command,
                    uow,
                    emitter,
                    operation_id,
                    f"{service.display_name} Likes Export",
                    by_id=traits is not None and traits.by_id,
                )

    async def _export(
        self,
        command: ExportLikesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        operation_id: str,
        name: str,
        *,
        by_id: bool,
    ) -> OperationResult:
        service, user_id = command.connector, command.user_id
        began_at = self.clock()
        writer = resolve_likes_writer(service, uow)
        like_repo = uow.get_like_repository()
        unsent = await like_repo.get_unsynced_likes("mixd", service, user_id=user_id)
        liked = await like_repo.count_liked_tracks(service="mixd", user_id=user_id)
        liked_at = {like.track_id: like.liked_at for like in unsent}
        waiting = list(liked_at)
        # Else the ones that fail each time could come first each time, and hide the rest.
        random.shuffle(waiting)
        goal = min(len(waiting), command.max_exports or len(waiting))

        # ``placed`` counts what is there, and what can be there.
        exported = placed = unsendable = tried = failed_in_a_row = 0
        errors: list[str] = []
        batch_size = settings.api.for_connector(service).batch_size
        while (
            placed < goal
            and tried < len(waiting)
            and failed_in_a_row < _GIVE_UP_AFTER
            and not self._is_time_up(command.time_limit, began_at)
        ):
            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=exported,
                    total=goal,
                    message=f"Sending likes, {exported} of {goal} are there...",
                )
            )
            room = goal - placed
            # A lookup costs the same for a full batch, whatever is sent of it.
            size = batch_size if by_id else min(batch_size, room)
            batch = waiting[tried : tried + size]
            tried += len(batch)
            stored = await uow.get_track_repository().find_tracks_by_ids(batch)
            there = SongsOnService(list(stored.values()), {})
            songs = there.songs
            if by_id:
                there = await _look_up(songs, service, writer, uow, user_id=user_id)
                songs, over = _within(room, there, service)
                # They have their id now, and take the place of a like that fails.
                waiting[tried:tried] = over
            answers = await _send(writer, songs)
            taken = [song for song, result in answers if result.outcome == "liked"]
            failed = [r.error for _, r in answers if r.outcome == "failed"]
            unsendable += len(answers) - len(taken) - len(failed)
            errors += [*there.unanswered.values(), *failed]
            exported += len(taken)
            placed += len(taken) + sum(r.may_be_there for _, r in answers)
            _ = await like_repo.save_track_likes_batch(
                [(song.id, service, liked_at[song.id]) for song in taken],
                user_id=user_id,
            )
            await commit_batch(uow)
            failed_in_a_row += bool(there.unanswered)
            shared_failure_counted = False
            for _, result in answers:
                if result.outcome == "liked":
                    failed_in_a_row = 0
                elif result.outcome == "failed":
                    failed_in_a_row += not (
                        result.shares_request and shared_failure_counted
                    )
                    shared_failure_counted |= result.shares_request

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
            exported=exported,
            errors=len(errors),
            unsendable=unsendable,
            waiting=len(waiting) - tried,
        )
        return _summary(
            name,
            exported=exported,
            errors=errors,
            unsendable=unsendable,
            waiting=len(waiting) - tried,
            already_there=liked - len(unsent),
            candidates=len(unsent),
        )

    def _is_time_up(self, limit: timedelta | None, began_at: float) -> bool:
        return limit is not None and self.clock() - began_at >= limit.total_seconds()


async def count_likes_to_send(
    services: Sequence[str], uow: UnitOfWorkProtocol, *, user_id: str
) -> dict[str, int]:
    """How many likes an export to each service would send now, as far as mixd knows."""
    takers = descriptors_with("likes_export")
    return await uow.get_like_repository().count_likes_to_send(
        "mixd",
        services,
        by_id={t.name for t in takers if t.likes is not None and t.likes.by_id},
        needs_isrc={t.name for t in takers if t.needs_isrc},
        user_id=user_id,
    )


async def _look_up(
    songs: Sequence[Track],
    service: str,
    writer: LikesWriter,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> SongsOnService:
    """Give the songs their id at the service. What was found stays, also on a refusal."""
    try:
        found = await with_service_ids(songs, service, writer, uow, user_id=user_id)
    except ConnectorActionRequiredError:
        await commit_batch(uow)
        raise
    await commit_batch(uow)
    return found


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


def _summary(
    name: str,
    *,
    exported: int,
    errors: Sequence[str],
    unsendable: int,
    waiting: int,
    already_there: int,
    candidates: int,
) -> OperationResult:
    result = OperationResult(operation_name=name)
    metrics = result.summary_metrics
    attempted = exported + len(errors)
    metrics.add("exported", exported, "Exported", significance=1)
    if unsendable:
        metrics.add("unsendable", unsendable, "Can't Be Sent", significance=2)
    if waiting:
        metrics.add("waiting", waiting, "Still Waiting", significance=3)
    if already_there > 0:
        metrics.add("already_liked", already_there, "Already Liked ✅", significance=4)
    if errors:
        metrics.add("errors", len(errors), "Errors", significance=5)
        # The log of runs and the failure message read the reason from here.
        result.metadata["error"] = (
            f"{len(errors)} of {attempted} likes failed to export (e.g. {errors[0]})"
        )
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
    """Send the user's likes to a connector."""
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
