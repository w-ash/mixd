"""Tests for ``mixd albums …``: the options reach the use case as given."""

from unittest.mock import patch

from typer.testing import CliRunner

from src.application.use_cases.enrich_albums import EnrichAlbumsResult
from src.domain.entities.operations import OperationResult
from src.interface.cli.app import app


def test_enrich_help_says_how_many_albums_one_run_takes() -> None:
    result = CliRunner().invoke(
        app, ["albums", "enrich", "--help"], env={"COLUMNS": "200"}
    )

    assert "default: 500" in result.output


def test_enrich_forwards_its_selectors_and_says_a_dry_run_wrote_nothing() -> None:
    outcome = EnrichAlbumsResult(result=OperationResult(operation_name="Album"))
    with patch(
        "src.application.use_cases.enrich_albums.run_enrich_albums",
        return_value=outcome,
    ) as run:
        result = CliRunner().invoke(
            app,
            [
                "albums",
                "enrich",
                "--limit",
                "5",
                "--refresh-older-than-days",
                "7",
                "--dry-run",
            ],
        )

    assert result.exit_code == 0
    assert "nothing was written" in result.output
    assert run.call_args.kwargs["limit"] == 5
    assert run.call_args.kwargs["refresh_older_than_days"] == 7
    assert run.call_args.kwargs["dry_run"] is True
