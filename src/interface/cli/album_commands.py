"""CLI commands for browsing and enriching albums."""

from typing import Annotated

from rich.markup import escape
from rich.table import Table
import typer

from src.application.use_cases.enrich_albums import EnrichAlbumsResult
from src.domain.entities.album import Album
from src.domain.entities.progress import ProgressEmitter
from src.domain.exceptions import NotFoundError
from src.domain.repositories.album import (
    ALBUM_SORTS,
    DEFAULT_ALBUM_SORT,
    AlbumSortBy,
)
from src.interface.cli.async_runner import run_async
from src.interface.cli.cli_helpers import (
    get_cli_user_id,
    parse_entity_id,
    render_tracks_table,
    run_with_progress,
    validate_sort,
)
from src.interface.cli.console import brand_status, get_console
from src.interface.cli.ui import display_operation_result

console = get_console()

app = typer.Typer(
    help="Browse and enrich the albums in your library",
    rich_help_panel="🎵 Track Operations",
)


@app.command(name="list")
def list_albums(
    search: Annotated[
        str | None, typer.Option("--search", "-q", help="Match title or artist")
    ] = None,
    artist: Annotated[
        str | None,
        typer.Option("--artist", help="Only albums credited to this artist UUID"),
    ] = None,
    sort: Annotated[
        str, typer.Option("--sort", help=f"One of: {', '.join(ALBUM_SORTS)}")
    ] = DEFAULT_ALBUM_SORT,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=200)] = 50,
) -> None:
    """List the albums in your library."""
    from src.application.use_cases.list_albums import run_list_albums

    sort_by: AlbumSortBy = validate_sort(sort, ALBUM_SORTS, default=DEFAULT_ALBUM_SORT)
    artist_id = parse_entity_id(artist, entity="artist") if artist else None

    with brand_status("Loading albums..."):
        result = run_async(
            run_list_albums(
                user_id=get_cli_user_id(),
                search=search,
                artist_id=artist_id,
                sort_by=sort_by,
                limit=limit,
            )
        )

    if not result.albums:
        console.print("[dim]No albums found.[/dim]")
        return

    table = Table(title=f"Albums ({result.total})")
    table.add_column("ID", style="dim", no_wrap=True)
    table.add_column("Title", style="cyan")
    table.add_column("Artists")
    table.add_column("Tracks", justify="right")
    table.add_column("Plays", justify="right")
    table.add_column("Released")
    table.add_column("Type")
    table.add_column("Connectors", style="dim")
    for album in result.albums:
        table.add_row(
            str(album.id),
            escape(album.title),
            escape(album.artists_display),
            str(result.track_counts.get(album.id, 0)),
            str(result.play_counts.get(album.id, 0)),
            _released(album),
            _type(album),
            ", ".join(result.connector_names.get(album.id, [])),
        )
    console.print(table)


@app.command(name="show")
def show_album(
    album_id: Annotated[str, typer.Argument(help="Album UUID", metavar="ALBUM_ID")],
) -> None:
    """Show one album with its tracks in order and its service editions."""
    from src.application.use_cases.get_album_detail import run_get_album_detail

    parsed = parse_entity_id(album_id, entity="album")
    try:
        with brand_status("Loading album..."):
            result = run_async(
                run_get_album_detail(user_id=get_cli_user_id(), album_id=parsed)
            )
    except NotFoundError as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1) from e

    album = result.album
    tracks = (
        "track(s) not in your library" if result.outside_library_ids else "track(s)"
    )
    console.print(
        f"[bold cyan]{escape(album.title)}[/bold cyan]"
        f" — {escape(album.artists_display)}"
    )
    console.print(
        f"[dim]{len(result.tracks)} {tracks} · released {_released(album)}"
        f" · type {_type(album)}"
        + (f" · MBID {album.release_group_mbid}" if album.release_group_mbid else "")
        + "[/dim]"
    )

    if result.tracks:
        placed = {entry.track.id: entry for entry in result.tracks}
        console.print(
            render_tracks_table(
                [entry.track for entry in result.tracks],
                title="Tracks",
                extra_columns=[
                    ("Disc", lambda t: str(placed[t.id].disc_number or "—")),
                    ("No.", lambda t: str(placed[t.id].track_number or "—")),
                ],
            )
        )

    if result.connector_mappings:
        table = Table(title="Connectors")
        table.add_column("Service", style="cyan")
        table.add_column("Edition")
        table.add_column("Primary", justify="center")
        table.add_column("URL", style="dim")
        for mapping in result.connector_mappings:
            table.add_row(
                mapping.connector_name,
                escape(mapping.title),
                "✓" if mapping.is_primary else "",
                mapping.external_url or "",
            )
        console.print(table)


def _released(album: Album) -> str:
    return album.release_date.strftime("%Y-%m-%d") if album.release_date else "—"


def _type(album: Album) -> str:
    """The type, then the secondary types: ``album (live, remix)``."""
    kind = album.album_type or "—"
    secondary = ", ".join(sorted(album.secondary_types))
    return f"{kind} ({secondary})" if secondary else kind


@app.command(name="enrich")
def enrich_albums(
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            "-n",
            min=1,
            help="Albums to process in this run (default: all that are due)",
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
    """Identify albums on MusicBrainz, and fill in covers and track positions.

    One run works through every album that is due, which can take many hours for
    a large library. It saves as it goes. Run it again to continue one that was
    interrupted.
    """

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
