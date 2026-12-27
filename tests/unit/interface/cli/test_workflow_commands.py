"""Tests for CLI workflow commands (database-backed).

Tests that workflow list and run commands use database-backed use cases
rather than file-based workflow loading.
"""

import json
from unittest.mock import patch
from uuid import uuid7

import pytest
from typer.testing import CliRunner

from src.application.use_cases._shared.playlist_results import PlaylistChanges
from src.application.use_cases.workflow_runs import ExecuteWorkflowRunResult
from src.domain.entities.workflow import WorkflowRun, WorkflowRunNode
from src.interface.cli.app import app
from tests.fixtures import (
    fake_run_async,
    make_track,
    make_workflow,
    make_workflow_def,
    plain,
)

runner = CliRunner()

# Shared mock data
_TEMPLATES = [
    make_workflow(
        id=1,
        definition=make_workflow_def(id="hidden_gems", name="Hidden Gems"),
    ),
    make_workflow(
        id=2,
        definition=make_workflow_def(
            id="current_obsessions", name="Current Obsessions"
        ),
    ),
]

_CUSTOM = make_workflow(
    id=3,
    definition=make_workflow_def(id="my_mix", name="My Mix"),
)

_MIXED = [*_TEMPLATES, _CUSTOM]


class TestWorkflowList:
    def test_list_table_shows_workflows(self):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_TEMPLATES),
        ):
            result = runner.invoke(app, ["workflow", "list"])

            assert result.exit_code == 0
            assert "Hidden Gems" in result.output
            # "Current Obsessions" may wrap across lines in the Rich table
            assert "Current" in result.output
            assert "Obsessions" in result.output

    def test_list_json_includes_db_id(self):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_TEMPLATES),
        ):
            result = runner.invoke(app, ["workflow", "list", "--format", "json"])

            assert result.exit_code == 0
            assert '"id": 1' in result.output
            assert '"slug": "hidden_gems"' in result.output

    def test_list_empty(self):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async([]),
        ):
            result = runner.invoke(app, ["workflow", "list"])

            assert result.exit_code == 0
            assert "No workflows found" in result.output


class TestWorkflowResolve:
    """Tests for _resolve_workflow identifier resolution."""

    def test_resolve_by_db_id(self):
        from src.interface.cli.workflow_commands import _resolve_workflow

        result = _resolve_workflow(_TEMPLATES, "2")
        assert result is not None
        assert result.id == 2
        assert result.definition.name == "Current Obsessions"

    def test_resolve_by_slug(self):
        from src.interface.cli.workflow_commands import _resolve_workflow

        result = _resolve_workflow(_TEMPLATES, "hidden_gems")
        assert result is not None
        assert result.id == 1

    @pytest.mark.parametrize("identifier", ["nonexistent", "999"])
    def test_resolve_unmatched_slug_or_id_returns_none(self, identifier: str):
        from src.interface.cli.workflow_commands import _resolve_workflow

        assert _resolve_workflow(_TEMPLATES, identifier) is None


def _run_async_sequence(*values):
    """side_effect for run_async that returns each value in turn.

    The `run` command calls run_async twice: first to list workflows, then to
    execute the resolved one. Closes each coroutine to avoid never-awaited
    warnings (mirrors fake_run_async).
    """
    seq = iter(values)

    def _closer(coro):
        coro.close()
        return next(seq)

    return _closer


class TestWorkflowRun:
    def test_run_unknown_workflow_exits_with_error(self):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_TEMPLATES),
        ):
            result = runner.invoke(app, ["workflow", "run", "nonexistent"])

            assert result.exit_code == 1
            assert "not found" in result.output

    def test_run_cancelled_shows_cancelled_panel_and_exits_zero(self):
        """A graceful shutdown (WorkflowCancelledError) surfaces as the use
        case's `cancelled` result — the CLI shows a Cancelled panel and exits 0
        (an orderly stop, not a failure). Regression guard for the old inline
        path that recorded graceful shutdown as `failed`.
        """
        from src.config.constants import WorkflowConstants

        cancelled = ExecuteWorkflowRunResult(
            status=WorkflowConstants.RUN_STATUS_CANCELLED,
            run_id=uuid7(),
            duration_ms=12,
            error_message="Cancelled by server during shutdown",
        )
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=_run_async_sequence(_TEMPLATES, cancelled),
        ):
            result = runner.invoke(app, ["workflow", "run", "hidden_gems"])

        assert result.exit_code == 0
        assert "Cancelled" in result.output

    def test_a_finished_run_names_the_songs_that_the_service_lacks(self):
        run_id = uuid7()
        completed = ExecuteWorkflowRunResult(
            status="completed", run_id=run_id, duration_ms=8
        )
        changes = PlaylistChanges(missing=[make_track(title="Lull", artist="Low")])
        node = WorkflowRunNode(
            node_details={"playlist_changes": changes.to_node_details("p1", "spotify")}
        )
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=_run_async_sequence(
                _TEMPLATES, completed, WorkflowRun(id=run_id, nodes=[node])
            ),
        ):
            result = runner.invoke(app, ["workflow", "run", "hidden_gems"])

        assert result.exit_code == 0, result.output
        assert "Spotify doesn't have 1 of the songs:\n  Lull by Low" in result.output

    def test_run_failed_exits_with_error(self):
        """A workflow that records `failed` exits non-zero."""
        from src.config.constants import WorkflowConstants

        failed = ExecuteWorkflowRunResult(
            status=WorkflowConstants.RUN_STATUS_FAILED,
            run_id=uuid7(),
            duration_ms=8,
            error_message="connector exploded",
        )
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=_run_async_sequence(_TEMPLATES, failed),
        ):
            result = runner.invoke(app, ["workflow", "run", "hidden_gems"])

        assert result.exit_code == 1
        assert "Failed" in result.output


class TestWorkflowExport:
    """Tests for workflow export command."""

    def test_export_requires_all_or_id(self):
        """Must provide --all or --id."""
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_MIXED),
        ):
            result = runner.invoke(app, ["workflow", "export"])

            assert result.exit_code == 1
            assert "Provide either --all or --id" in result.output

    def test_export_all_and_id_mutually_exclusive(self):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_MIXED),
        ):
            result = runner.invoke(
                app, ["workflow", "export", "--all", "--id", "my_mix"]
            )

            assert result.exit_code == 1
            assert "mutually exclusive" in result.output

    def test_export_all_writes_every_workflow(self, tmp_path):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_MIXED),
        ):
            result = runner.invoke(
                app, ["workflow", "export", "--all", "-o", str(tmp_path)]
            )

            assert result.exit_code == 0
            assert "Exported 3 workflow(s)" in result.output

            exported = tmp_path / "my_mix.json"
            assert exported.exists()
            data = json.loads(exported.read_text())
            assert data["definition"]["name"] == "My Mix"

            # Every workflow exports now — there is no template/custom split.
            assert (tmp_path / "hidden_gems.json").exists()
            assert (tmp_path / "current_obsessions.json").exists()

    def test_export_by_id(self, tmp_path):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_MIXED),
        ):
            result = runner.invoke(
                app, ["workflow", "export", "--id", "my_mix", "-o", str(tmp_path)]
            )

            assert result.exit_code == 0
            assert "Exported 1 workflow(s)" in result.output

            exported = tmp_path / "my_mix.json"
            assert exported.exists()
            data = json.loads(exported.read_text())
            assert data["definition"]["id"] == "my_mix"

    def test_export_by_numeric_id(self, tmp_path):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_MIXED),
        ):
            result = runner.invoke(
                app, ["workflow", "export", "--id", "3", "-o", str(tmp_path)]
            )

            assert result.exit_code == 0
            exported = tmp_path / "my_mix.json"
            assert exported.exists()

    def test_export_unknown_id_exits_with_error(self):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_MIXED),
        ):
            result = runner.invoke(app, ["workflow", "export", "--id", "nonexistent"])

            assert result.exit_code == 1
            assert "not found" in result.output

    def test_export_creates_output_dir(self, tmp_path):
        nested = tmp_path / "subdir" / "exports"
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(_MIXED),
        ):
            result = runner.invoke(
                app, ["workflow", "export", "--id", "my_mix", "-o", str(nested)]
            )

            assert result.exit_code == 0
            assert (nested / "my_mix.json").exists()


class TestWorkflowSeedPersonal:
    """Tests for the seed-personal CLI command."""

    @pytest.mark.parametrize("count", [3, 0])
    def test_seed_personal_table_output_reports_the_count(self, count: int):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(count),
        ):
            result = runner.invoke(app, ["workflow", "seed-personal"])

        assert result.exit_code == 0
        assert f"Seeded {count} personal workflow(s)" in plain(result.output)

    def test_seed_personal_json_output(self):
        with patch(
            "src.interface.cli.workflow_commands.run_async",
            side_effect=fake_run_async(2),
        ):
            result = runner.invoke(
                app, ["workflow", "seed-personal", "--format", "json"]
            )

            assert result.exit_code == 0
            assert '"seeded": 2' in result.output
