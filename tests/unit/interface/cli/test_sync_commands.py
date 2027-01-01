"""CLI tests for `mixd sync run`, `mixd sync schedule` and the shared orchestration.

The use cases and ``run_schedule_command`` are tested elsewhere; these assert
the thin CLI shell — option parsing, target resolution/validation, the
mutual-exclusion + ``--at`` rules, and that the right target identity is
forwarded. ``run_schedule_command`` is patched at each command module's call
site (per the cli-patterns rule) so no database is touched.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from src.application.services.sync_target_runner import SyncTargetRunOutcome
from src.application.use_cases._shared.sync_targets import SyncOptions
from src.application.use_cases.schedules import (
    ListSchedulesResult,
    ScheduleListEntry,
)
from src.domain.entities.operations import OperationResult, SyncCheckpointStatus
from src.domain.entities.schedule import Schedule
from src.domain.exceptions import ConnectorAuthRequiredError, SyncAlreadyRunningError
from src.interface.cli.app import app
from tests.fixtures import plain

pytestmark = pytest.mark.unit

runner = CliRunner()


class TestSyncRun:
    @pytest.fixture
    def ran(self) -> Iterator[AsyncMock]:
        outcome = SyncTargetRunOutcome(
            status="completed", result=OperationResult(operation_name="Likes export")
        )
        with patch(
            "src.application.services.sync_target_runner.run_sync_by_hand",
            AsyncMock(return_value=outcome),
        ) as run:
            yield run

    def test_the_options_reach_the_sync(self, ran: AsyncMock) -> None:
        result = runner.invoke(
            app,
            "sync run lastfm:plays --mode full --since 2025-03-01 --until 2025-03-31",
        )

        assert result.exit_code == 0, result.output
        assert ran.await_args.args[1:] == (
            "lastfm:plays",
            SyncOptions(
                mode="full",
                since=datetime(2025, 3, 1, tzinfo=UTC),
                # The day that the user names is part of the range.
                until=datetime(2025, 3, 31, 23, 59, 59, 999999, tzinfo=UTC),
            ),
        )

    def test_the_heading_is_the_name_that_the_user_knows(self, ran: AsyncMock) -> None:
        ran.return_value = SyncTargetRunOutcome(
            status="completed",
            result=OperationResult(operation_name="apply_playlist_assignments"),
        )

        result = runner.invoke(app, ["sync", "run", "spotify:playlist_rules"])

        assert "Spotify playlist rules" in plain(result.output)
        assert "apply_playlist_assignments" not in result.output

    @pytest.mark.parametrize(
        "arguments",
        [
            ["bogus:plays"],
            ["lastfm:likes_export", "--force"],
            ["spotify:likes", "--limit", "0"],
        ],
    )
    def test_what_no_sync_can_do_is_refused(
        self, ran: AsyncMock, arguments: list[str]
    ) -> None:
        result = runner.invoke(app, ["sync", "run", *arguments])

        assert result.exit_code == 2  # typer.BadParameter
        ran.assert_not_awaited()

    @pytest.fixture
    def to_take_back(self) -> int:
        return 0

    @pytest.fixture
    def waiting(self, to_take_back: int) -> Iterator[None]:
        status = SyncCheckpointStatus(
            target="apple:likes_export",
            service="apple",
            last_sync_timestamp=None,
            has_previous_sync=False,
            unsent_count=11570,
            to_take_back_count=to_take_back,
        )
        with patch(
            "src.application.use_cases.sync_checkpoints.get_sync_checkpoint_statuses",
            AsyncMock(return_value=[status]),
        ):
            yield

    @pytest.mark.usefixtures("waiting")
    @pytest.mark.parametrize(
        ("options", "answer", "runs"),
        [
            ([], "n\n", False),
            ([], "", False),
            ([], "y\n", True),
            (["--limit", "5"], "", True),
            (["--yes"], "", True),
        ],
        ids=["no", "nobody there", "yes", "a limit", "a script"],
    )
    def test_an_export_that_does_more_says_so_and_asks(
        self, ran: AsyncMock, options: list[str], answer: str, runs: bool
    ) -> None:
        result = runner.invoke(
            app, ["sync", "run", "apple:likes_export", *options], input=answer
        )

        said = " ".join(plain(result.output).split())
        assert "adds each song to your library" in said
        assert "11,570" in said
        assert ran.await_count == runs

    @pytest.mark.usefixtures("waiting")
    @pytest.mark.parametrize(("answer", "saves"), [("n\n", False), ("y\n", True)])
    @pytest.mark.parametrize("action", [["--daily", "--at", "03:00"], ["--enable"]])
    def test_a_schedule_of_it_asks_too(
        self, action: list[str], answer: str, saves: bool
    ) -> None:
        with patch("src.interface.cli.sync_commands.run_schedule_command") as save:
            result = runner.invoke(
                app, ["sync", "schedule", "apple:likes_export", *action], input=answer
            )

        said = " ".join(plain(result.output).split())
        assert "adds each song to your library" in said
        assert "11,570" in said
        assert save.called is saves

    @pytest.mark.usefixtures("waiting")
    def test_an_export_that_only_sends_asks_nothing(self, ran: AsyncMock) -> None:
        result = runner.invoke(app, ["sync", "run", "lastfm:likes_export"])

        assert result.exit_code == 0, result.output
        assert "11,570 likes to send" in plain(result.output)
        ran.assert_awaited_once()

    @pytest.mark.usefixtures("waiting")
    def test_a_limit_of_0_reaches_the_export(self, ran: AsyncMock) -> None:
        result = runner.invoke(
            app, ["sync", "run", "lastfm:likes_export", "--limit", "0"]
        )

        assert result.exit_code == 0, result.output
        assert ran.await_args.args[2] == SyncOptions(limit=0)

    @pytest.mark.usefixtures("waiting")
    @pytest.mark.parametrize("to_take_back", [3])
    @pytest.mark.parametrize("options", [[], ["--limit", "5"]])
    def test_an_export_that_takes_likes_back_asks_first(
        self, ran: AsyncMock, options: list[str]
    ) -> None:
        """A limit holds back only what is sent."""
        result = runner.invoke(
            app, ["sync", "run", "lastfm:likes_export", *options], input="n\n"
        )

        assert "3 likes to take back" in plain(result.output)
        ran.assert_not_awaited()

    def test_a_sync_that_runs_already_exits_1_in_plain_words(
        self, ran: AsyncMock
    ) -> None:
        ran.side_effect = SyncAlreadyRunningError("Apple Music plays")

        result = runner.invoke(app, ["sync", "run", "apple:plays"])

        assert result.exit_code == 1
        said = " ".join(result.output.split())
        assert "mixd is syncing Apple Music plays right now." in said

    def test_a_dead_sign_in_exits_1_and_says_how_to_connect(
        self, ran: AsyncMock
    ) -> None:
        ran.return_value = SyncTargetRunOutcome(
            status="failed", error=ConnectorAuthRequiredError("spotify", "reconnect")
        )

        result = runner.invoke(app, ["sync", "run", "spotify:likes"])

        assert result.exit_code == 1
        assert "mixd connectors auth spotify" in plain(result.output)

    def test_a_sync_that_reports_a_failure_exits_1_and_says_why(
        self, ran: AsyncMock
    ) -> None:
        """A sync returns a failure that it handled; it doesn't raise it."""
        failed = OperationResult(operation_name="Last.fm Play Import")
        failed.summary_metrics.add("errors", 1, "Errors")
        failed.metadata["error"] = "1 of 9 plays failed (e.g. Foo [feat. Baz] [/b])"
        ran.return_value = SyncTargetRunOutcome(status="failed", result=failed)

        result = runner.invoke(app, ["sync", "run", "lastfm:plays"])

        assert result.exit_code == 1
        said = " ".join(plain(result.output).split())
        assert "1 of 9 plays failed (e.g. Foo [feat. Baz] [/b])" in said

    def test_a_sync_that_raises_says_why_word_for_word(self, ran: AsyncMock) -> None:
        """An error can name a song, and Rich reads its brackets as a style."""
        error = RuntimeError("Can't store Foo [feat. Baz] [/b]")
        ran.return_value = SyncTargetRunOutcome(status="failed", error=error)

        result = runner.invoke(app, ["sync", "run", "spotify:likes"])

        assert result.exit_code == 1
        said = " ".join(plain(result.output).split())
        assert "Can't store Foo [feat. Baz] [/b]" in said


class TestSyncSchedule:
    def test_valid_target_forwards_options(self) -> None:
        with patch("src.interface.cli.sync_commands.run_schedule_command") as m_run:
            result = runner.invoke(
                app, ["sync", "schedule", "lastfm:plays", "--daily", "--at", "02:00"]
            )
        assert result.exit_code == 0, result.output
        assert "Traceback" not in plain(result.output)
        spec = m_run.call_args.args[0]
        assert spec.sync_target == "lastfm:plays"
        assert spec.daily is True
        assert spec.at == "02:00"

    def test_unknown_target_is_rejected(self) -> None:
        result = runner.invoke(
            app, ["sync", "schedule", "bogus:thing", "--daily", "--at", "02:00"]
        )
        assert result.exit_code == 2  # typer.BadParameter
        assert "Traceback" not in plain(result.output)

    def test_missing_target_without_list_errors(self) -> None:
        result = runner.invoke(app, ["sync", "schedule"])
        assert result.exit_code == 2
        assert "Traceback" not in plain(result.output)

    def test_list_renders_one_row_per_schedule(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("COLUMNS", "200")
        listing = ListSchedulesResult(
            entries=[
                ScheduleListEntry(
                    schedule=Schedule(
                        user_id="default",
                        sync_target="lastfm:plays",
                        hour=2,
                        minute=0,
                        consecutive_failures=3,
                    ),
                    target_label="Last.fm plays",
                )
            ]
        )
        with patch(
            "src.application.runner.execute_use_case",
            AsyncMock(return_value=listing),
        ):
            result = runner.invoke(app, ["sync", "schedule", "--list"])

        assert result.exit_code == 0, result.output
        output = plain(result.output)
        row = next(line for line in output.splitlines() if "Last.fm plays" in line)
        assert "sync: Last.fm plays" in row
        assert "Daily at 02:00 (UTC)" in row
        assert "enabled" in row
        assert re.search(r"│\s*3\s*│$", row.rstrip()), row


class TestScheduleValidationRules:
    """These reach the REAL run_schedule_command — validation happens before any
    DB access, so no patching of run_async is needed."""

    def test_two_actions_conflict(self) -> None:
        result = runner.invoke(
            app, ["sync", "schedule", "lastfm:plays", "--daily", "--remove"]
        )
        assert result.exit_code == 2
        assert "only one" in plain(result.output)

    def test_cadence_requires_at(self) -> None:
        result = runner.invoke(app, ["sync", "schedule", "lastfm:plays", "--daily"])
        assert result.exit_code == 2
        assert "--at" in plain(result.output)

    def test_bad_time_format_rejected(self) -> None:
        result = runner.invoke(
            app, ["sync", "schedule", "lastfm:plays", "--daily", "--at", "25:99"]
        )
        assert result.exit_code == 2
        assert "Traceback" not in plain(result.output)


class TestWorkflowSchedule:
    def test_resolves_workflow_and_forwards(self) -> None:
        fake = MagicMock()
        fake.id = MagicMock()
        fake.definition.name = "My Flow"
        with (
            patch(
                "src.interface.cli.workflow_commands._get_available_workflows",
                return_value=[fake],
            ),
            patch(
                "src.interface.cli.workflow_commands._resolve_workflow",
                return_value=fake,
            ),
            patch("src.interface.cli.workflow_commands.run_schedule_command") as m_run,
        ):
            result = runner.invoke(
                app,
                [
                    "workflow",
                    "schedule",
                    "my-flow",
                    "--weekly",
                    "sunday",
                    "--at",
                    "6:30",
                ],
            )
        assert result.exit_code == 0, result.output
        spec = m_run.call_args.args[0]
        assert spec.workflow_id is fake.id
        assert spec.weekly == "sunday"
        assert spec.at == "6:30"

    def test_unknown_workflow_exits_1(self) -> None:
        with (
            patch(
                "src.interface.cli.workflow_commands._get_available_workflows",
                return_value=[],
            ),
            patch(
                "src.interface.cli.workflow_commands._resolve_workflow",
                return_value=None,
            ),
            patch("src.interface.cli.workflow_commands.run_schedule_command") as m_run,
        ):
            result = runner.invoke(app, ["workflow", "schedule", "ghost"])
        assert result.exit_code == 1
        m_run.assert_not_called()
