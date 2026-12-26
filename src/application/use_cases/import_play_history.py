"""Imports what a user played on a service, from its API or from an export file.

Every service takes the same request. What it can do is declared by its connector,
and how it reads, resumes and limits itself is the business of its importer.
"""

from attrs import Factory, define

from src.application.services.play_import_orchestrator import PlayImportOrchestrator
from src.application.use_cases._shared.after_import import complete_after_import
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.utilities.timing import ExecutionTimer
from src.config import get_logger
from src.config.constants import BusinessLimits
from src.config.logging import logging_context
from src.domain.entities import OperationResult
from src.domain.entities.progress import NullProgressEmitter, ProgressEmitter
from src.domain.exceptions import ConnectorActionRequiredError
from src.domain.repositories.play import PlayImportRequest
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class ImportTracksCommand:
    """Whose plays to import, from which service, and how."""

    user_id: str
    service: str
    request: PlayImportRequest = Factory(PlayImportRequest)


@define(slots=True)
class ImportTracksUseCase:
    """Downloads a user's plays, stores them, and finds the song of each."""

    async def execute(
        self,
        command: ImportTracksCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> OperationResult:
        """Import the plays and return the counts.

        A failure of the import itself is a failed result, not an exception.

        Raises:
            ValueError: If the service doesn't take the mode.
            ConnectorActionRequiredError: If the user, or the person who runs the
                server, has to act first. It says what to do, and a failed result
                would bury that.
        """
        service, mode = command.service, command.request.mode
        connector = uow.get_service_connector_provider().describe(service)
        if mode not in connector.import_modes:
            taken = ", ".join(connector.import_modes) or "none"
            raise ValueError(
                f"{connector.display_name} takes no play import in the mode {mode!r}; "
                f"it takes: {taken}"
            )

        timer = ExecutionTimer()
        with logging_context(
            operation="import_tracks_use_case", service=service, mode=mode
        ):
            try:
                result = await self._import(
                    command, uow, progress_emitter or NullProgressEmitter()
                )
            except ConnectorActionRequiredError:
                raise
            except Exception as e:
                logger.error(
                    "Play import failed",
                    service=service,
                    mode=mode,
                    error=str(e),
                    error_type=type(e).__name__,
                    exc_info=True,
                )
                failed = OperationResult(
                    operation_name=f"{connector.display_name} Play Import",
                    execution_time=timer.stop() / 1000.0,
                )
                failed.summary_metrics.add("errors", 1, "Errors", significance=1)
                failed.metadata["error"] = str(e)
                return failed

        # The importer reports a failed pipeline in its result without raising, so
        # reaching this point is no proof of success.
        if result.is_failure:
            logger.error(
                "Play import failed",
                service=service,
                mode=mode,
                error=result.failure_message,
            )
        else:
            logger.info(
                "Play import completed",
                service=service,
                mode=mode,
                track_plays=result.summary_metrics.get("track_plays"),
            )
        return result

    @staticmethod
    async def _import(
        command: ImportTracksCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter,
    ) -> OperationResult:
        """Store the plays as the service states them, then find their songs."""
        plays = uow.get_play_import_provider()
        importer = await plays.create_play_importer(
            command.service, command.request.mode, uow
        )
        orchestrator = PlayImportOrchestrator(
            resolver_factory=plays.create_play_resolver
        )
        result = await orchestrator.import_plays_two_phase(
            importer=importer,
            uow=uow,
            user_id=command.user_id,
            progress_emitter=progress_emitter,
            request=command.request,
        )
        await commit_batch(uow)
        # One that failed before it read anything has a service that doesn't answer.
        answered = not result.is_failure or result.summary_metrics.get("raw_plays")
        if answered and command.request.retry_older:
            await _retry_older_plays(orchestrator, command, uow, result)
        await complete_after_import(uow, user_id=command.user_id)
        return result


async def _retry_older_plays(
    orchestrator: PlayImportOrchestrator,
    command: ImportTracksCommand,
    uow: UnitOfWorkProtocol,
    result: OperationResult,
) -> None:
    """Give the service's older uncounted plays another try.

    Adds how many are counted now to the import's result, in a count of its own: the poll
    policy reads the others as what is new. The import has committed its own work, so
    a failure here is logged and does not change its result.
    """
    try:
        found = await orchestrator.retry_uncounted(
            command.service, uow, user_id=command.user_id
        )
    except Exception:
        logger.exception("Retry of older plays failed", service=command.service)
        await uow.rollback()
        return
    if found:
        result.summary_metrics.add(
            "older_plays_found",
            found,
            "Older Plays That Found Their Song",
            significance=11,
        )


async def run_import(
    user_id: str,
    service: str,
    request: PlayImportRequest,
    *,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Import plays in a session of its own.

    Raises:
        ValueError: If the service doesn't take the mode.
    """
    from src.application.runner import execute_use_case

    command = ImportTracksCommand(user_id=user_id, service=service, request=request)
    return await execute_use_case(
        lambda uow: ImportTracksUseCase().execute(command, uow, progress_emitter),
        user_id=user_id,
        statement_timeout=BusinessLimits.BULK_IMPORT_STATEMENT_TIMEOUT,
    )
