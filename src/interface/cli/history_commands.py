"""CLI commands for play history: import of export files, and sync checkpoints."""

from pathlib import Path
from typing import Annotated

from rich.markup import escape
import typer

from src.config import settings
from src.domain.entities import SyncCheckpointStatus
from src.domain.repositories.play import PlayImportRequest
from src.interface.cli.async_runner import run_async
from src.interface.cli.cli_helpers import (
    get_cli_user_id,
    run_import_with_progress,
    validate_file_path,
)
from src.interface.cli.console import get_console, print_brand_title
from src.interface.cli.ui import display_sync_result

console = get_console()

# Create history subcommand app
app = typer.Typer(
    help="Import play files and see how far each sync got",
    no_args_is_help=True,
    rich_help_panel="📊 Play History",
)


@app.command(name="import-spotify")
def import_spotify_cmd(
    file_path: Annotated[
        Path | None,
        typer.Argument(
            help="Path to Spotify JSON export file. If not provided, processes all Streaming_History_Audio_*.json files in data/imports/"
        ),
    ] = None,
) -> None:
    """Import play history from Spotify JSON export file(s).

    This command processes JSON files from Spotify's data export feature. To get your data:
    1. Go to Spotify Account Overview → Privacy Settings → Request Data
    2. Wait for Spotify to prepare your data (can take several days)
    3. Download and extract the files
    4. Place files in data/imports/ or provide a specific path

    Without a file path: Processes all Streaming_History_Audio_*.json files in data/imports/
    and moves them to data/imports/imported/ when complete.

    With a file path: Processes the specified file only (does not move it).

    The import will create tracks in your local library and record when you played them.
    """
    if file_path:
        # Single file mode (original behavior)
        _import_single_spotify_file(file_path)
    else:
        # Batch mode: process all pending files
        _import_all_spotify_files()


def _import_single_spotify_file(file_path: Path) -> None:
    """Import a single Spotify JSON file."""
    # Validate file
    validate_file_path(file_path)

    # Check file size and warn if very large
    file_size_mb = file_path.stat().st_size / (1024 * 1024)
    if file_size_mb > settings.import_settings.file_size_warning_mb:
        console.print(
            f"[yellow]Large file detected ({file_size_mb:.1f}MB). This may take several minutes.[/yellow]"
        )

    console.print(f"[cyan]Processing:[/cyan] {escape(file_path.name)}")

    # Execute import with unified progress context
    result = run_import_with_progress(
        "spotify", PlayImportRequest(mode="file", file=file_path)
    )

    display_sync_result(result)
    console.print(f"[bold green]✓ Imported {escape(file_path.name)}[/bold green]")


def _import_all_spotify_files() -> None:
    """Import all Spotify JSON files from the imports directory."""
    from src.application.services.batch_file_import_service import (
        BatchFileImportService,
    )

    imports_dir = settings.import_settings.imports_dir
    imported_dir = settings.import_settings.imported_dir
    pattern = "Streaming_History_Audio_*.json"

    # Create batch import service with import executor
    service = BatchFileImportService(import_executor=run_import_with_progress)

    # Discover files
    pending_files = service.discover_files(imports_dir, pattern)

    if not pending_files:
        console.print(
            f"[yellow]No Spotify history files found in {imports_dir}[/yellow]"
        )
        console.print(f"[dim]Looking for files matching pattern: {pattern}[/dim]")
        return

    # Display files to be imported
    print_brand_title(f"Found {len(pending_files)} file(s) to import")
    for idx, file_path in enumerate(pending_files, 1):
        console.print(f"  {idx}. {escape(file_path.name)}")

    console.print()

    # Execute batch import with progress tracking
    from src.domain.entities.progress import NullProgressEmitter

    # Note: Using NullProgressEmitter since each file import creates its own progress
    result = service.import_files_batch(
        service="spotify",
        imports_dir=imports_dir,
        imported_dir=imported_dir,
        pattern=pattern,
        progress_emitter=NullProgressEmitter(),
    )

    # Display summary
    console.print("\n[bold]Import Summary[/bold]")
    console.print(f"  [green]✓ Successful:[/green] {result.successful}")
    if result.failed > 0:
        console.print(f"  [red]✗ Failed:[/red] {result.failed}")
    for heading, files in (
        ("Failed, and still in the folder", result.failed_files),
        ("Imported, but not every play", result.incomplete_files),
    ):
        if files:
            console.print(f"\n[bold]{heading}:[/bold]")
        for name, reason in files.items():
            console.print(f"  [red]• {escape(name)}[/red]: {escape(reason)}")
    if result.failed_files or result.incomplete_files:
        raise typer.Exit(1)
    console.print("[bold green]✓ Batch import completed![/bold green]")


@app.command(name="checkpoints")
def checkpoints_cmd() -> None:
    """Show how far each sync target got.

    Displays when each service was last synced and whether a previous sync exists,
    helping you decide if an incremental import is needed.
    """
    run_async(_show_checkpoints_async())


async def _render_checkpoints_table() -> None:
    """Fetch checkpoint statuses and render them (raising body of the command)."""
    from rich.table import Table

    from src.application.use_cases.sync_checkpoints import get_sync_checkpoint_statuses

    statuses = await get_sync_checkpoint_statuses(get_cli_user_id())

    if not statuses:
        console.print("[yellow]No sync checkpoints found.[/yellow]")
        return

    table = Table(title="Sync Checkpoints")
    table.add_column("Target", style="cyan")
    table.add_column("Last Sync", style="dim")
    table.add_column("Has Previous", justify="center")
    table.add_column("Last Checked", style="dim")
    table.add_column("Status")

    for s in statuses:
        table.add_row(
            s.target,
            str(s.last_sync_timestamp) if s.last_sync_timestamp else "Never",
            "[green]Yes[/green]" if s.has_previous_sync else "[dim]No[/dim]",
            str(s.last_polled_at) if s.last_polled_at else "—",
            _poll_status_cell(s),
        )

    console.print(table)


def _poll_status_cell(status: SyncCheckpointStatus) -> str:
    """Render a checkpoint's polling health.

    A possible gap outranks health: a poller can be perfectly on schedule and
    still have lost plays if the window saturated between two on-time checks, so
    reporting "healthy" there would hide the one thing worth acting on.

    An em dash means "not polled", not "broken" — most checkpoints are not
    adaptively polled and must not read as failures.
    """
    if status.possible_gap:
        return "[yellow]Possible gap[/yellow]"
    if status.poll_health == "overdue":
        return "[red]Overdue[/red]"
    if status.poll_health == "healthy":
        return "[green]Healthy[/green]"
    return "[dim]—[/dim]"


async def _show_checkpoints_async() -> None:
    """Display checkpoint statuses in a Rich table."""
    try:
        await _render_checkpoints_table()
    except Exception as e:
        from src.interface.cli.cli_helpers import handle_cli_error

        handle_cli_error(e, "Failed to get checkpoints")
