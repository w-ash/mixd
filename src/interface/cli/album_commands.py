"""CLI commands for enriching albums."""

from typing import Annotated

import typer

from src.application.use_cases._shared.enrichment_run import DEFAULT_ENRICHMENT_LIMIT
from src.application.use_cases.enrich_albums import EnrichAlbumsResult
from src.domain.entities.progress import ProgressEmitter
from src.interface.cli.cli_helpers import get_cli_user_id, run_with_progress
from src.interface.cli.console import get_console
from src.interface.cli.ui import display_operation_result

console = get_console()

app = typer.Typer(
    help="Enrich the albums in your library",
    rich_help_panel="🎵 Track Operations",
)


@app.callback()
def album_callback() -> None:
    """Keep ``enrich`` a named command while it is the only one."""


@app.command(name="enrich")
def enrich_albums(
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            "-n",
            min=1,
            help=f"Albums to process in one run "
            f"(default: {DEFAULT_ENRICHMENT_LIMIT}). Run again for the next ones",
        ),
    ] = None,
    refresh_older_than_days: Annotated[
        int,
        typer.Option(
            "--refresh-older-than-days",
            min=0,
            help="Also re-check albums resolved more than N days ago",
        ),
    ] = 30,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report what would change, write nothing")
    ] = False,
) -> None:
    """Identify albums on MusicBrainz, and fill in covers and track positions."""

    async def _enrich(emitter: ProgressEmitter) -> EnrichAlbumsResult:
        from src.application.use_cases.enrich_albums import run_enrich_albums

        return await run_enrich_albums(
            user_id=get_cli_user_id(),
            limit=limit,
            refresh_older_than_days=refresh_older_than_days,
            dry_run=dry_run,
            progress_emitter=emitter,
        )

    result = run_with_progress(_enrich)
    display_operation_result(result.result)
    if dry_run:
        console.print("[dim]Dry run — nothing was written.[/dim]")
