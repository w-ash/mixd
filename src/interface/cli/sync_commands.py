"""CLI commands that run and schedule syncs.

`mixd sync run <target>` runs one now; `mixd sync schedule <target>` runs it
daily or weekly in the background. The targets come from what the connectors
declare (``_shared/sync_targets.py``). A target that the server polls by itself,
such as ``spotify:plays``, runs here but takes no schedule: a fixed cadence would
switch its adaptive one off.

Scheduling is the sync-side peer of `mixd workflow schedule`; both are thin
wrappers over the shared ``run_schedule_command`` orchestrator.
"""

from datetime import UTC, datetime, time
from typing import Annotated, Literal

from rich.prompt import Confirm
from rich.table import Table
import typer

from src.domain.exceptions import SyncAlreadyRunningError
from src.interface.cli.cli_helpers import (
    ScheduleCommandSpec,
    describe_cadence,
    format_next_run,
    get_cli_user_id,
    handle_cli_error,
    parse_date_string,
    run_schedule_command,
    run_with_progress,
    validate_date_range,
    validate_sync_target_arg,
)
from src.interface.cli.console import get_console, get_error_console
from src.interface.cli.ui import display_sync_result

console = get_console()
err_console = get_error_console()

app = typer.Typer(
    help="Sync plays and likes with your services, now or on a schedule",
    no_args_is_help=True,
    rich_markup_mode="rich",
)


YesOption = Annotated[
    bool, typer.Option("--yes", "-y", help="Skip confirmation prompt")
]


def _explain(target: str, *, asks: bool, is_limited: bool = False) -> None:
    """Print what a sync does beside its work, before it does it.

    An export of likes also says how many it sends and takes back. It asks before it
    takes one back, which no limit holds up, or before it sends them all to a service
    that does more with a like than like the song.
    """
    from src.application.use_cases import sync_checkpoints
    from src.application.use_cases._shared.sync_targets import require_sync_target
    from src.interface.cli.async_runner import run_async

    spec = require_sync_target(target)
    if spec.note is not None:
        console.print(f"[yellow]{spec.note}[/yellow]")
    if spec.kind != "likes_export":
        return
    try:
        [status] = run_async(
            sync_checkpoints.get_sync_checkpoint_statuses(get_cli_user_id(), target)
        )
    except Exception as e:
        handle_cli_error(e, "Failed to count the likes to send")
    to_take_back = status.to_take_back_count or 0
    console.print(f"{status.unsent_count or 0:,} likes to send")
    if to_take_back:
        console.print(
            f"{to_take_back:,} likes to take back, because you rated the song lower"
        )
    if (
        asks
        and (to_take_back or (spec.note is not None and not is_limited))
        and not Confirm.ask("Go on?", default=False)
    ):
        console.print("[dim]Cancelled[/dim]")
        raise typer.Exit(0)


@app.command(name="run")
def run_sync(
    target: Annotated[
        str,
        typer.Argument(help="Sync target, e.g. lastfm:plays / spotify:likes"),
    ],
    mode: Annotated[
        Literal["incremental", "full"] | None,
        typer.Option("--mode", help="How far to read plays"),
    ] = None,
    since: Annotated[
        str | None, typer.Option("--since", help="Plays from this day on, YYYY-MM-DD")
    ] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="Plays up to this day, YYYY-MM-DD")
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            "-l",
            min=0,
            help="Stop after this many; an import of likes finishes its page, and an "
            "export with 0 only takes likes back",
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Start again instead of going on"),
    ] = False,
    yes: YesOption = False,
) -> None:
    """Run one sync now and show its result.

    Examples: `mixd sync run lastfm:plays --since 2025-03-01` /
    `mixd sync run lastfm:likes_export --limit 100`.
    """
    from src.application.services.sync_target_runner import run_sync_by_hand
    from src.application.use_cases._shared.sync_targets import (
        SyncOptions,
        require_sync_target,
    )

    since_at = parse_date_string(since, "since")
    until_at = parse_date_string(until, "until")
    validate_date_range(since_at, until_at)
    if until_at is not None:
        # The day itself is part of the range.
        until_at = datetime.combine(until_at, time.max, tzinfo=UTC)
    try:
        spec = require_sync_target(target)
        options = SyncOptions(
            mode=mode,
            since=since_at,
            until=until_at,
            limit=limit,
            force=force,
        )
        spec.check(options)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e

    _explain(target, asks=not yes, is_limited=limit is not None)
    try:
        outcome = run_with_progress(
            lambda emitter: run_sync_by_hand(
                get_cli_user_id(), target, options, emitter=emitter
            )
        )
    except SyncAlreadyRunningError as e:
        handle_cli_error(e, spec.label)
    if outcome.error:
        handle_cli_error(outcome.error, f"{spec.label}: sync failed")
    if outcome.result:
        display_sync_result(outcome.result, spec.label)


@app.command(name="schedule")
def schedule_sync(
    target: Annotated[
        str | None,
        typer.Argument(
            help="Sync target, e.g. lastfm:plays / spotify:likes / lastfm:likes_export"
        ),
    ] = None,
    daily: Annotated[
        bool, typer.Option("--daily", help="Run every day at --at")
    ] = False,
    weekly: Annotated[
        str | None,
        typer.Option("--weekly", help="Run weekly on this weekday, e.g. sunday"),
    ] = None,
    at: Annotated[
        str | None, typer.Option("--at", help="Time of day, HH:MM (24-hour)")
    ] = None,
    tz: Annotated[
        str | None,
        typer.Option("--tz", help="IANA timezone (default: detected local zone)"),
    ] = None,
    enable: Annotated[
        bool, typer.Option("--enable", help="Enable the existing schedule")
    ] = False,
    disable: Annotated[
        bool, typer.Option("--disable", help="Disable the existing schedule")
    ] = False,
    remove: Annotated[
        bool, typer.Option("--remove", help="Remove the schedule")
    ] = False,
    list_all: Annotated[
        bool, typer.Option("--list", help="List all of your schedules")
    ] = False,
    yes: YesOption = False,
) -> None:
    """Schedule a background sync to run daily or weekly.

    With a target and no action options, prints that target's current schedule.
    Examples: `mixd sync schedule lastfm:plays --daily --at 02:00` /
    `mixd sync schedule spotify:likes --weekly sunday --at 03:30`.
    """
    if list_all:
        _list_schedules()
        return

    if target is None:
        raise typer.BadParameter("a sync target is required (or pass --list)")

    validated = validate_sync_target_arg(target)
    if daily or weekly is not None or enable:
        _explain(validated, asks=not yes)
    run_schedule_command(
        ScheduleCommandSpec(
            user_id=get_cli_user_id(),
            label=f"sync '{validated}'",
            sync_target=validated,
            daily=daily,
            weekly=weekly,
            at=at,
            tz=tz,
            enable=enable,
            disable=disable,
            remove=remove,
        )
    )


def _list_schedules() -> None:
    """Render every schedule the user has (workflow + sync) in one table."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.schedules import (
        ListSchedulesCommand,
        ListSchedulesUseCase,
    )
    from src.interface.cli.async_runner import run_async

    user_id = get_cli_user_id()
    try:
        result = run_async(
            execute_use_case(
                lambda uow: ListSchedulesUseCase().execute(
                    ListSchedulesCommand(user_id=user_id), uow
                ),
                user_id=user_id,
            )
        )
    except Exception as e:
        handle_cli_error(e, "Failed to list schedules")

    if not result.entries:
        console.print("[dim]No schedules configured.[/dim]")
        return

    table = Table(title="Schedules", show_header=True, header_style="bold magenta")
    table.add_column("Target", style="cyan")
    table.add_column("Cadence", style="green")
    table.add_column("Next run", style="dim")
    table.add_column("Status")
    table.add_column("Failures", justify="right")

    for entry in result.entries:
        s = entry.schedule
        status = (
            "[green]enabled[/green]" if s.status == "enabled" else "[dim]disabled[/dim]"
        )
        failures = (
            f"[red]{s.consecutive_failures}[/red]" if s.consecutive_failures else "0"
        )
        table.add_row(
            f"{s.target_type}: {entry.target_label}",
            describe_cadence(s),
            format_next_run(s),
            status,
            failures,
        )

    console.print(table)
