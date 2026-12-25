"""What `mixd history import-spotify` says, and how it exits."""

from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from src.config import settings
from src.domain.entities import OperationResult
from src.interface.cli.app import app
from tests.fixtures import plain

pytestmark = pytest.mark.unit

runner = CliRunner()


def _failed() -> OperationResult:
    result = OperationResult(operation_name="Spotify Play Import")
    result.summary_metrics.add("errors", 1, "Errors")
    result.metadata["error"] = "export.json is no Spotify export [1]"
    return result


def test_a_file_that_fails_exits_1_and_says_why(tmp_path: Path):
    export = tmp_path / "export.json"
    export.write_text("{}")

    with patch(
        "src.interface.cli.history_commands.run_import_with_progress",
        return_value=_failed(),
    ):
        result = runner.invoke(app, ["history", "import-spotify", str(export)])

    assert result.exit_code == 1
    assert "export.json is no Spotify export" in plain(result.output)
    assert "Imported" not in plain(result.output)


def test_a_folder_with_a_file_that_fails_exits_1_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings.import_settings, "imports_dir", tmp_path)
    monkeypatch.setattr(settings.import_settings, "imported_dir", tmp_path / "done")
    (tmp_path / "Streaming_History_Audio_[old].json").write_text("{}")

    with patch(
        "src.interface.cli.history_commands.run_import_with_progress",
        return_value=_failed(),
    ):
        result = runner.invoke(app, ["history", "import-spotify"])

    said = " ".join(plain(result.output).split())
    assert result.exit_code == 1
    # On the list of what is there, and in the summary.
    assert "1. Streaming_History_Audio_[old].json" in said
    assert "Streaming_History_Audio_[old].json: export.json is no Spotify" in said
    assert "export [1]" in said
