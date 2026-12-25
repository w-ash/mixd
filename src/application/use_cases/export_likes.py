"""Like on a service the songs that the user likes in mixd.

Works for any connector that declares ``likes_export``. Likes are only added: a
like that the user takes back here stays there.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final

from attrs import define

from src.application.connector_protocols import LikesWriter
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_resolver import resolve_likes_writer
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
from src.domain.services.sync_progress import failures_in_a_row, in_turn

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


@define(slots=True)
class ExportLikesUseCase:
    """Sends the likes that a service doesn't have yet, batch by batch.

    A like that came from the service, or that was sent before, is on record there
    and is not sent. One that fails has no such record, so a later export sends it
    again, when all the others had their turn (``in_turn``). So does one that the
    service can't be told about: it never gets there, and is counted apart, because
    the user can do nothing about it.

    Only a like that got there counts for the limit. The export ends early when the
    service takes none any more.
    """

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
            async with tracked_operation(
                emitter, f"Exporting Likes to {service.display_name}"
            ) as operation_id:
                return await self._export(
                    command,
                    uow,
                    emitter,
                    operation_id,
                    f"{service.display_name} Likes Export",
                )

    async def _export(
        self,
        command: ExportLikesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        operation_id: str,
        name: str,
    ) -> OperationResult:
        service, user_id = command.connector, command.user_id
        writer = resolve_likes_writer(service, uow)
        like_repo = uow.get_like_repository()
        unsent = await like_repo.get_unsynced_likes("mixd", service, user_id=user_id)
        liked = await like_repo.count_liked_tracks(service="mixd", user_id=user_id)
        checkpoints = uow.get_checkpoint_repository()
        checkpoint = await checkpoints.get_or_create_sync_checkpoint(
            user_id=user_id, service=service, entity_type="likes_export"
        )
        waiting = in_turn((like.track_id for like in unsent), checkpoint.cursor)
        goal = min(len(waiting), command.max_exports or len(waiting))

        exported = unsendable = tried = failed_in_a_row = 0
        errors: list[str] = []
        batch_size = settings.api.for_connector(service).batch_size
        while (
            exported < goal
            and tried < len(waiting)
            and failed_in_a_row < _GIVE_UP_AFTER
        ):
            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=exported,
                    total=goal,
                    message=f"Sending likes, {exported} of {goal} are there...",
                )
            )
            batch = waiting[tried : tried + min(batch_size, goal - exported)]
            songs = await uow.get_track_repository().find_tracks_by_ids(batch)
            sent = [songs[track_id] for track_id in batch if track_id in songs]
            results = await _send(writer, sent, failed_in_a_row=failed_in_a_row)
            # An export that gives up half-way through a batch leaves the rest untried.
            answered = sent[: len(results)]
            tried += len(batch)
            taken = [
                song
                for song, result in zip(answered, results, strict=True)
                if result.outcome == "liked"
            ]
            errors += [r.error for r in results if r.outcome == "failed"]
            unsendable += sum(r.outcome == "unsendable" for r in results)
            failed_in_a_row = _failed_in_a_row(failed_in_a_row, results)
            _ = await like_repo.save_track_likes_batch(
                [(song.id, service, None) for song in taken], user_id=user_id
            )
            exported += len(taken)
            last_tried = answered[-1].id if len(results) < len(sent) else batch[-1]
            checkpoint = await checkpoints.save_sync_checkpoint(
                checkpoint.with_update(
                    timestamp=datetime.now(UTC), cursor=str(last_tried)
                )
            )
            await commit_batch(uow)

        if not waiting:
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
        )
        return _summary(
            name,
            exported=exported,
            errors=errors,
            gave_up=failed_in_a_row >= _GIVE_UP_AFTER,
            unsendable=unsendable,
            already_there=liked - len(unsent),
            candidates=len(unsent),
        )


def _failed_in_a_row(before: int, results: Sequence[LikeResult]) -> int:
    """A like that can't be sent says nothing about the service, so it isn't counted."""
    return failures_in_a_row(
        before, (r.outcome == "liked" for r in results if r.outcome != "unsendable")
    )


async def _send(
    writer: LikesWriter, songs: Sequence[Track], *, failed_in_a_row: int = 0
) -> list[LikeResult]:
    """Send one batch. If it fails as a whole, send its songs one by one.

    So a song that makes the service refuse the whole batch costs only itself. The
    answers end where the export has to give up, and the songs after it were not sent.
    """
    try:
        results = await writer.add_likes(songs)
        if len(results) == len(songs):
            return results
        error = f"The service answered for {len(results)} of {len(songs)} likes"
    except ConnectorActionRequiredError:
        # The service refuses every other batch too, and the user has to act.
        raise
    except Exception as e:
        logger.exception("Sending a batch of likes failed")
        error = str(e) or type(e).__name__
    if len(songs) == 1:
        return [LikeResult("failed", error)]

    alone: list[LikeResult] = []
    for song in songs:
        if _failed_in_a_row(failed_in_a_row, alone) >= _GIVE_UP_AFTER:
            break
        alone += await _send(writer, [song])
    return alone


def _summary(
    name: str,
    *,
    exported: int,
    errors: Sequence[str],
    gave_up: bool,
    unsendable: int,
    already_there: int,
    candidates: int,
) -> OperationResult:
    result = OperationResult(operation_name=name)
    metrics = result.summary_metrics
    attempted = exported + len(errors)
    metrics.add("exported", exported, "Exported", significance=1)
    if unsendable:
        metrics.add("unsendable", unsendable, "Can't Be Sent", significance=2)
    if already_there > 0:
        metrics.add("already_liked", already_there, "Already Liked ✅", significance=3)
    if errors:
        metrics.add("errors", len(errors), "Errors", significance=4)
        # The log of runs and the failure message read the reason from here.
        reason = (
            f"{len(errors)} of {attempted} likes failed to export (e.g. {errors[0]})"
        )
        if gave_up:
            reason += (
                f". The service took none of the last {_GIVE_UP_AFTER},"
                " so the export stopped early"
            )
        result.metadata["error"] = reason
    metrics.add("candidates", candidates, "Candidates", significance=5)
    if attempted:
        metrics.add(
            "success_rate",
            exported / attempted * 100,
            "Success Rate",
            format="percent",
            significance=6,
        )
    return result


async def run_likes_export(
    user_id: str,
    *,
    connector: str,
    max_exports: int | None = None,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Send the user's likes to a connector."""
    from src.application.runner import execute_use_case

    command = ExportLikesCommand(
        user_id=user_id, connector=connector, max_exports=max_exports
    )
    return await execute_use_case(
        lambda uow: ExportLikesUseCase().execute(command, uow, progress_emitter),
        user_id=user_id,
    )
