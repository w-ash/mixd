"""ImportTracksUseCase: one request for every service, and what a failure becomes."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.application.services.play_import_orchestrator import PlayImportOrchestrator
from src.application.use_cases.import_play_history import (
    ImportTracksCommand,
    ImportTracksUseCase,
)
from src.domain.entities import OperationResult
from src.domain.entities.connector import ConnectorDescriptor
from src.domain.exceptions import ConnectorQuotaExhaustedError
from src.domain.repositories.play import PlayImportRequest
from tests.fixtures import make_mock_uow


def _uow(importer_error: Exception | None = None) -> MagicMock:
    """UoW with one service, whose play importer is built or fails to be."""
    uow = make_mock_uow()
    uow.get_service_connector_provider().describe.return_value = ConnectorDescriptor(
        name="newfm",
        display_name="New FM",
        category="streaming",
        auth_method="oauth",
        capabilities=frozenset({"history_import_api", "history_import_file"}),
        import_modes=("incremental", "file"),
    )
    uow.get_play_import_provider.return_value.create_play_importer = AsyncMock(
        side_effect=importer_error
    )
    return uow


def _command(**request) -> ImportTracksCommand:
    return ImportTracksCommand(
        user_id="u1", service="newfm", request=PlayImportRequest(**request)
    )


def _two_phase(result: OperationResult):
    return patch.object(
        PlayImportOrchestrator, "import_plays_two_phase", AsyncMock(return_value=result)
    )


@pytest.mark.parametrize("request_", [{"mode": "file"}, {"file": Path("/x.json")}])
def test_a_file_and_its_mode_belong_together(request_: dict) -> None:
    with pytest.raises(ValueError, match="takes a file in the mode 'file'"):
        PlayImportRequest(**request_)


async def test_an_undeclared_mode_is_refused_before_any_request() -> None:
    uow = _uow()

    with pytest.raises(ValueError, match=r"New FM takes no play import .* 'full'"):
        await ImportTracksUseCase().execute(_command(mode="full"), uow)

    uow.get_play_import_provider().create_play_importer.assert_not_awaited()


async def test_the_request_reaches_the_importer_of_its_mode() -> None:
    uow = _uow()
    command = _command(mode="file", file=Path("/export.json"))
    imported = OperationResult(operation_name="test")

    with _two_phase(imported) as run:
        result = await ImportTracksUseCase().execute(command, uow)

    assert result is imported
    uow.get_play_import_provider().create_play_importer.assert_awaited_once_with(
        "newfm", "file", uow
    )
    assert run.await_args.kwargs["request"] is command.request


async def test_a_failed_import_is_a_failed_result() -> None:
    result = await ImportTracksUseCase().execute(
        _command(), _uow(RuntimeError("Connection failed"))
    )

    assert result.is_failure
    assert result.failure_message == "Connection failed"


async def test_a_refusal_that_somebody_must_act_on_is_no_result() -> None:
    """PDR-003: a failed result would bury the outage and let callers go on."""
    with pytest.raises(ConnectorQuotaExhaustedError):
        await ImportTracksUseCase().execute(
            _command(), _uow(ConnectorQuotaExhaustedError("newfm"))
        )


def _result(**counts: int) -> OperationResult:
    result = OperationResult(operation_name="test")
    for name, value in counts.items():
        result.summary_metrics.add(name, value, name)
    return result


def _retry(**outcome):
    return patch.object(PlayImportOrchestrator, "retry_uncounted", AsyncMock(**outcome))


async def test_an_import_without_new_plays_still_tries_the_older_ones() -> None:
    """What they give is counted apart: the poll policy reads the other counts."""
    uow = _uow()

    with _two_phase(_result(raw_plays=0, imported=0)), _retry(return_value=3) as retry:
        result = await ImportTracksUseCase().execute(_command(), uow)

    assert result.to_counts() == {
        "raw_plays": 0,
        "imported": 0,
        "older_plays_found": 3,
    }
    assert not result.is_failure
    retry.assert_awaited_once_with("newfm", uow, user_id="u1")


async def test_plays_that_found_no_song_do_not_stop_the_retry() -> None:
    new = _result(raw_plays=1, connector_plays=1, track_plays=0, errors=1)

    with _two_phase(new), _retry(return_value=1):
        result = await ImportTracksUseCase().execute(_command(), _uow())

    assert result.to_counts()["older_plays_found"] == 1


async def test_a_retry_that_fails_does_not_fail_the_import() -> None:
    uow = _uow()
    before = {"raw_plays": 2, "connector_plays": 2, "track_plays": 2}

    with (
        _two_phase(_result(**before)),
        _retry(side_effect=RuntimeError("no songs today")),
    ):
        result = await ImportTracksUseCase().execute(_command(), uow)

    assert not result.is_failure
    assert result.to_counts() == before
    uow.rollback.assert_awaited_once_with()


async def test_an_import_that_read_nothing_because_it_failed_tries_no_older_ones() -> (
    None
):
    """Each try rests a play for a day, and the service doesn't answer now."""
    with _two_phase(_result(errors=1)), _retry(return_value=1):
        result = await ImportTracksUseCase().execute(_command(), _uow())

    assert result.to_counts() == {"errors": 1}


async def test_a_run_that_somebody_waits_for_tries_no_older_ones() -> None:
    with _two_phase(_result(raw_plays=0)), _retry(return_value=1):
        result = await ImportTracksUseCase().execute(
            _command(retry_older=False), _uow()
        )

    assert result.to_counts() == {"raw_plays": 0}


async def test_a_failed_last_step_does_not_fail_the_import() -> None:
    """The plays are committed first, and the steps after it still run."""
    uow = _uow()
    connectors = uow.get_connector_repository()
    connectors.list_unlinked_credit_sources.side_effect = RuntimeError("no artists")
    imported = OperationResult(operation_name="test")

    with _two_phase(imported):
        result = await ImportTracksUseCase().execute(_command(), uow)

    assert result is imported
    assert not imported.is_failure
    steps = [name for name, _, _ in uow.mock_calls]
    assert steps.index("commit_batch") < steps.index("savepoint")
    uow.rollback.assert_awaited_once_with()
