"""CLI commands for track operations: show, merge, list, playlists."""

from typing import Annotated
from uuid import UUID

from rich.panel import Panel
from rich.prompt import Confirm
from rich.table import Table
import typer

from src.domain.exceptions import NotFoundError
from src.domain.repositories.resolution import NegativeListing, NegativeListingKind
from src.domain.repositories.track import DEFAULT_LIBRARY_SCOPE, LibraryScope
from src.interface.cli.async_runner import run_async
from src.interface.cli.cli_helpers import (
    get_cli_user_id,
    handle_cli_error,
    validate_track_sort,
)
from src.interface.cli.console import GOLD, get_console, print_brand_title

console = get_console()

# Create track commands app
track_app = typer.Typer(
    name="tracks",
    help="Track management operations",
    no_args_is_help=True,
)


@track_app.command("merge")
def merge_tracks(
    winner_id: Annotated[
        UUID, typer.Option("--winner-id", help="Track ID that will keep all references")
    ],
    loser_id: Annotated[
        UUID,
        typer.Option("--loser-id", help="Track ID that will be merged and deleted"),
    ],
    force: Annotated[
        bool, typer.Option("--force", help="Skip confirmation prompt")
    ] = False,
) -> None:
    """Merge two duplicate tracks by moving all references to the winner track.

    This operation:
    1. Moves all plays, likes, playlist entries, etc. from loser to winner
    2. Soft-deletes the loser track
    3. Cannot be undone easily

    Use with caution!
    """
    if winner_id == loser_id:
        console.print("[red]Error: Cannot merge track with itself[/red]")
        raise typer.Exit(1)

    async def _merge_tracks_async():
        from src.application.runner import execute_use_case
        from src.application.use_cases.get_track_details import (
            GetTrackDetailsCommand,
            GetTrackDetailsUseCase,
        )
        from src.application.use_cases.merge_tracks import (
            MergeTracksCommand,
            MergeTracksUseCase,
        )

        user_id = get_cli_user_id()

        # Step 1: Fetch both tracks for confirmation display
        try:
            winner_result = await execute_use_case(
                lambda uow: GetTrackDetailsUseCase().execute(
                    GetTrackDetailsCommand(user_id=user_id, track_id=winner_id),
                    uow,
                ),
                user_id=user_id,
            )
            loser_result = await execute_use_case(
                lambda uow: GetTrackDetailsUseCase().execute(
                    GetTrackDetailsCommand(user_id=user_id, track_id=loser_id),
                    uow,
                ),
                user_id=user_id,
            )
        except NotFoundError as e:
            console.print(f"[red]Error: {e}[/red]")
            raise typer.Exit(1) from e

        winner_track = winner_result.track
        loser_track = loser_result.track

        # Step 2: Show track details
        print_brand_title("Track Merge Preview")

        table = Table(title="Tracks to Merge")
        table.add_column("Role", style="bold")
        table.add_column("ID", justify="right")
        table.add_column("Title", style="cyan")
        table.add_column("Artists")
        table.add_column("Album", style="dim")

        table.add_row(
            "Winner (keeps data)",
            str(winner_track.id),
            winner_track.title,
            winner_track.artists_display,
            winner_track.album or "—",
        )

        table.add_row(
            "Loser (will be deleted)",
            str(loser_track.id),
            loser_track.title,
            loser_track.artists_display,
            loser_track.album or "—",
        )

        console.print(table)

        if winner_track.has_same_identity_as(loser_track):
            console.print(
                "[green]Tracks have matching identifiers (safe to merge)[/green]"
            )
        else:
            console.print(
                "[yellow]Warning: Tracks don't have matching identifiers[/yellow]"
            )

        # Step 3: Confirm merge unless forced
        if not force:
            console.print("\n[yellow]This will:[/yellow]")
            console.print(
                "  - Move ALL plays, likes, playlist entries from loser to winner"
            )
            console.print("  - Soft-delete the loser track")
            console.print("  - This operation is difficult to undo")

            if not Confirm.ask(
                "\n[bold]Are you sure you want to merge these tracks?[/bold]"
            ):
                console.print("[yellow]Merge cancelled[/yellow]")
                raise typer.Exit(0)

        # Step 4: Perform merge via use case
        console.print(f"\n[{GOLD}]Merging tracks...[/]")

        result = await execute_use_case(
            lambda uow: MergeTracksUseCase().execute(
                MergeTracksCommand(
                    user_id=user_id,
                    winner_id=winner_id,
                    loser_id=loser_id,
                ),
                uow,
            ),
            user_id=user_id,
        )

        console.print(
            f"[green]Successfully merged tracks! Winner track ID: {result.merged_track.id}[/green]"
        )

    try:
        run_async(_merge_tracks_async())
    except Exception as e:
        handle_cli_error(e, "Error during merge")


@track_app.command("show")
def show_track(
    track_id: Annotated[str, typer.Argument(help="Track UUID to display")],
) -> None:
    """Show detailed information about a track including likes, plays, and playlists."""

    parsed_id = UUID(track_id)

    async def _show_track_async():
        from src.application.runner import execute_use_case
        from src.application.use_cases.get_track_details import (
            GetTrackDetailsCommand,
            GetTrackDetailsUseCase,
        )

        user_id = get_cli_user_id()
        try:
            result = await execute_use_case(
                lambda uow: GetTrackDetailsUseCase().execute(
                    GetTrackDetailsCommand(user_id=user_id, track_id=parsed_id),
                    uow,
                ),
                user_id=user_id,
            )
        except NotFoundError as e:
            console.print(f"[red]Error: {e}[/red]")
            raise typer.Exit(1) from e

        track = result.track

        # Basic details table
        table = Table(title=f"Track {track_id} Details")
        table.add_column("Property", style="bold")
        table.add_column("Value")

        table.add_row("ID", str(track.id))
        table.add_row("Title", track.title)
        table.add_row("Artists", track.artists_display)
        table.add_row("Album", track.album or "—")
        table.add_row(
            "Duration", f"{track.duration_ms}ms" if track.duration_ms else "—"
        )
        table.add_row("ISRC", track.isrc or "—")

        console.print(table)
        if result.outside_library:
            console.print(
                "[yellow]Not in your library: you haven't played, liked, rated, "
                "tagged or saved it.[/yellow]"
            )

        # Connector mappings
        if result.connector_mappings:
            mapping_table = Table(title="Connector Mappings")
            mapping_table.add_column("Connector", style="cyan")
            mapping_table.add_column("Track ID")
            for m in result.connector_mappings:
                mapping_table.add_row(m.connector_name, m.connector_track_id)
            console.print(mapping_table)

        # Like status
        if result.like_status:
            like_table = Table(title="Liked On")
            like_table.add_column("Service", style="cyan")
            like_table.add_column("Liked At", style="dim")
            for service, info in result.like_status.items():
                like_table.add_row(
                    service,
                    str(info.liked_at) if info.liked_at else "—",
                )
            console.print(like_table)

        # Play summary
        play = result.play_summary
        if play.total_plays > 0:
            console.print(
                Panel(
                    f"[cyan]Total Plays:[/cyan] {play.total_plays}\n"
                    f"[cyan]First Played:[/cyan] {play.first_played or '—'}\n"
                    f"[cyan]Last Played:[/cyan] {play.last_played or '—'}",
                    title="Play Summary",
                )
            )

        # Playlist memberships
        if result.playlists:
            pl_table = Table(title="Playlist Memberships")
            pl_table.add_column("ID", justify="right", style="cyan")
            pl_table.add_column("Name", style="green")
            for p in result.playlists:
                pl_table.add_row(str(p.id), p.name)
            console.print(pl_table)

    try:
        run_async(_show_track_async())
    except Exception as e:
        handle_cli_error(e, "Failed to show track")


@track_app.command("list")
def list_tracks(
    query: Annotated[
        str | None,
        typer.Option("--query", "-q", help="Search tracks by title/artist"),
    ] = None,
    liked: Annotated[
        bool | None,
        typer.Option("--liked/--not-liked", help="Filter by liked status"),
    ] = None,
    connector: Annotated[
        str | None,
        typer.Option("--connector", "-c", help="Filter by connector (e.g., 'spotify')"),
    ] = None,
    sort: Annotated[
        str,
        typer.Option(
            "--sort",
            "-s",
            help=(
                "Sort order (e.g. last_played_desc, plays_desc, title_asc, "
                "added_desc, duration_asc)"
            ),
        ),
    ] = "last_played_desc",
    library: Annotated[
        LibraryScope,
        typer.Option(
            "--library",
            help="Tracks in your library, the ones not in it, or all of them",
        ),
    ] = DEFAULT_LIBRARY_SCOPE,
    limit: Annotated[
        int,
        typer.Option("--limit", "-l", help="Number of tracks to show"),
    ] = 50,
    offset: Annotated[
        int,
        typer.Option("--offset", "-o", help="Skip this many tracks"),
    ] = 0,
    output_format: Annotated[
        str,
        typer.Option("--format", "-f", help="Output format: table or json"),
    ] = "table",
) -> None:
    """List tracks in your library with optional search and filtering."""
    # Validate before entering the async body so BadParameter surfaces as a
    # clean Typer usage error (exit 2) instead of hitting handle_cli_error.
    sort_by = validate_track_sort(sort)

    async def _list_tracks_async():
        import json as json_mod

        from src.application.runner import execute_use_case
        from src.application.use_cases.list_tracks import (
            ListTracksCommand,
            ListTracksUseCase,
        )

        user_id = get_cli_user_id()
        result = await execute_use_case(
            lambda uow: ListTracksUseCase().execute(
                ListTracksCommand(
                    user_id=user_id,
                    query=query,
                    liked=liked,
                    connector=connector,
                    library=library,
                    sort_by=sort_by,
                    limit=limit,
                    offset=offset,
                ),
                uow,
            ),
            user_id=user_id,
        )

        if not result.tracks:
            console.print("[yellow]No tracks found.[/yellow]")
            return

        if output_format == "json":
            data = [
                {
                    "id": t.id,
                    "title": t.title,
                    "artists": [a.credited_name for a in t.artists],
                    "album": t.album,
                    "liked": t.id in result.liked_track_ids if t.id else False,
                    "outside_library": t.id in result.outside_library_ids,
                }
                for t in result.tracks
            ]
            console.print(json_mod.dumps(data, indent=2))
            return

        table = Table(
            title=f"Tracks ({result.offset + 1}-{result.offset + len(result.tracks)} of {result.total})"
        )
        table.add_column("ID", justify="right", style="cyan")
        table.add_column("Title", style="green")
        table.add_column("Artists")
        table.add_column("Album", style="dim")
        table.add_column("Liked", justify="center")

        for t in result.tracks:
            is_liked = t.id in result.liked_track_ids if t.id else False
            table.add_row(
                str(t.id),
                f"{t.title} [dim](not in your library)[/dim]"
                if t.id in result.outside_library_ids
                else t.title,
                t.artists_display,
                t.album or "—",
                "[green]Yes[/green]" if is_liked else "—",
            )

        console.print(table)

    try:
        run_async(_list_tracks_async())
    except Exception as e:
        handle_cli_error(e, "Failed to list tracks")


@track_app.command("playlists")
def track_playlists(
    track_id: Annotated[str, typer.Argument(help="Track UUID to look up")],
) -> None:
    """Show which playlists contain a given track."""

    parsed_id = UUID(track_id)

    async def _track_playlists_async():
        from src.application.runner import execute_use_case
        from src.application.use_cases.get_track_playlists import (
            GetTrackPlaylistsCommand,
            GetTrackPlaylistsUseCase,
        )

        user_id = get_cli_user_id()
        try:
            result = await execute_use_case(
                lambda uow: GetTrackPlaylistsUseCase().execute(
                    GetTrackPlaylistsCommand(user_id=user_id, track_id=parsed_id),
                    uow,
                ),
                user_id=user_id,
            )
        except NotFoundError as e:
            console.print(f"[red]Error: {e}[/red]")
            raise typer.Exit(1) from e

        if not result.playlists:
            console.print(f"[yellow]Track {track_id} is not in any playlists.[/yellow]")
            return

        table = Table(title=f"Playlists containing track {track_id}")
        table.add_column("ID", justify="right", style="cyan")
        table.add_column("Name", style="green")
        table.add_column("Description", style="dim")
        table.add_column("Tracks", justify="right")

        for p in result.playlists:
            table.add_row(
                str(p.id),
                p.name,
                (p.description or "—")[:50],
                str(len(p.tracks)),
            )

        console.print(table)

    try:
        run_async(_track_playlists_async())
    except Exception as e:
        handle_cli_error(e, "Failed to get track playlists")


@track_app.command("relink")
def relink_mapping(
    track_id: Annotated[str, typer.Argument(help="Current track UUID")],
    mapping_id: Annotated[str, typer.Argument(help="Mapping UUID to relink")],
    new_track_id: Annotated[
        str, typer.Option("--new-track-id", help="Target track UUID")
    ],
) -> None:
    """Move a connector mapping from one track to another."""

    async def _relink():
        from src.application.runner import execute_use_case
        from src.application.use_cases.relink_connector_track import (
            RelinkConnectorTrackCommand,
            RelinkConnectorTrackUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: RelinkConnectorTrackUseCase().execute(
                RelinkConnectorTrackCommand(
                    user_id=user_id,
                    mapping_id=UUID(mapping_id),
                    new_track_id=UUID(new_track_id),
                    current_track_id=UUID(track_id),
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        run_async(_relink())
    except Exception as e:
        handle_cli_error(e, "Failed to relink mapping")

    console.print(
        f"[green]Relinked mapping {mapping_id} to track {new_track_id}[/green]"
    )


@track_app.command("unlink")
def unlink_mapping(
    track_id: Annotated[str, typer.Argument(help="Track UUID")],
    mapping_id: Annotated[str, typer.Argument(help="Mapping UUID to remove")],
) -> None:
    """Remove a connector mapping from a track."""

    async def _unlink():
        from src.application.runner import execute_use_case
        from src.application.use_cases.unlink_connector_track import (
            UnlinkConnectorTrackCommand,
            UnlinkConnectorTrackUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: UnlinkConnectorTrackUseCase().execute(
                UnlinkConnectorTrackCommand(
                    user_id=user_id,
                    mapping_id=UUID(mapping_id),
                    current_track_id=UUID(track_id),
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        run_async(_unlink())
    except Exception as e:
        handle_cli_error(e, "Failed to unlink mapping")

    console.print(f"[green]Unlinked mapping {mapping_id} from track {track_id}[/green]")


@track_app.command("set-primary")
def set_primary_mapping(
    track_id: Annotated[str, typer.Argument(help="Track UUID")],
    mapping_id: Annotated[str, typer.Argument(help="Mapping UUID to make primary")],
) -> None:
    """Set a connector mapping as the primary source for a track."""

    async def _set_primary():
        from src.application.runner import execute_use_case
        from src.application.use_cases.set_primary_mapping import (
            SetPrimaryMappingCommand,
            SetPrimaryMappingUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: SetPrimaryMappingUseCase().execute(
                SetPrimaryMappingCommand(
                    user_id=user_id,
                    mapping_id=UUID(mapping_id),
                    track_id=UUID(track_id),
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        run_async(_set_primary())
    except Exception as e:
        handle_cli_error(e, "Failed to set primary mapping")

    console.print(
        f"[green]Set mapping {mapping_id} as primary for track {track_id}[/green]"
    )


def _fetch_negatives(
    kind: NegativeListingKind, connector_track_id: str | None
) -> list[NegativeListing]:
    """Read one half of the negative cache, optionally narrowed to one id."""
    from src.application.use_cases.list_resolution_negatives import (
        run_list_resolution_negatives,
    )

    user_id = get_cli_user_id()
    ct_ids = [UUID(connector_track_id)] if connector_track_id is not None else None

    return run_async(run_list_resolution_negatives(user_id, kind, ct_ids)).listings


def _render_negatives(
    listings: list[NegativeListing], *, title: str, track_column: str, misses: bool
) -> None:
    """Render a negative-cache listing.

    Shared by both commands because both are answering the same question in
    the same shape — which connector track, which of my tracks, and (for the
    dead half) how badly. Only the column labels differ, so only they are
    parameters.
    """
    table = Table(title=title)
    table.add_column("Connector Track", style="dim")
    table.add_column("Connector", style="cyan")
    table.add_column(track_column, style="dim")
    table.add_column("Title", style="cyan")
    if misses:
        table.add_column("Misses", style="yellow", justify="right")
    for listing in listings:
        row = [
            str(listing.connector_track_id),
            f"{listing.connector_name}:{listing.connector_track_identifier}",
            str(listing.track_id) if listing.track_id else "—",
            listing.track_title or "(deleted track)",
        ]
        if misses:
            row.append(str(listing.consecutive_misses))
        table.add_row(*row)
    console.print(table)


@track_app.command("rejections")
def list_rejections(
    connector_track_id: Annotated[
        str | None,
        typer.Argument(
            help="Connector track UUID. Omit to list every active rejection."
        ),
    ] = None,
) -> None:
    """Show which candidates are currently refused — for one connector track,
    or across the whole library when no connector track is given.

    Shows every un-withdrawn rejection regardless of matcher version. A pair
    the current matcher has stopped enforcing is not suppressing anything
    today, but it is still a standing refusal a person may want gone for good,
    and hiding it would make `unreject` unable to reach it.
    """
    try:
        listings = _fetch_negatives("rejected", connector_track_id)
    except Exception as e:
        handle_cli_error(e, "Failed to list rejections")

    if not listings:
        console.print("[dim]No active rejections.[/dim]")
        return

    _render_negatives(
        listings,
        title="Rejected candidates",
        track_column="Candidate Track",
        misses=False,
    )
    console.print(
        "[dim]Withdraw with: mixd tracks unreject <connector-track-id> "
        "<candidate-track-id>[/dim]"
    )


@track_app.command("dead-ids")
def list_dead_ids(
    connector_track_id: Annotated[
        str | None,
        typer.Argument(help="Connector track UUID. Omit to list every candidate."),
    ] = None,
) -> None:
    """Show connector identifiers that have stopped resolving.

    The drill-down behind the `dead_id_candidates` figure on the matching
    drift report. Nothing is retired automatically — providers relink and
    redirect far more often than they delete, so a disappearing id is usually
    transient and mixd will not unlink your track on its own. These are the
    ones that have now missed enough times, over a long enough stretch, to be
    worth a look: relink them, or leave them and they will clear themselves
    the moment the provider answers again.
    """
    try:
        listings = _fetch_negatives("dead_id", connector_track_id)
    except Exception as e:
        handle_cli_error(e, "Failed to list dead ids")

    if not listings:
        console.print("[dim]No identifiers look dead.[/dim]")
        return

    _render_negatives(
        listings,
        title="Identifiers that stopped resolving",
        track_column="Mapped Track",
        misses=True,
    )
    console.print("[dim]Relink with: mixd tracks relink <mapping-id> <track-id>[/dim]")


@track_app.command("unreject")
def unreject_mapping(
    connector_track_id: Annotated[str, typer.Argument(help="Connector track UUID")],
    candidate_track_id: Annotated[
        str, typer.Argument(help="Candidate track UUID to un-reject")
    ],
) -> None:
    """Withdraw a remembered cannot-link rejection so the pair can match again.

    Use `mixd tracks rejections <connector-track-id>` first to find the
    candidate track ids currently suppressed for a connector track.
    """

    async def _unreject():
        from src.application.runner import execute_use_case
        from src.application.use_cases.unreject_mapping_candidate import (
            UnrejectMappingCandidateCommand,
            UnrejectMappingCandidateUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: UnrejectMappingCandidateUseCase().execute(
                UnrejectMappingCandidateCommand(
                    user_id=user_id,
                    connector_track_id=UUID(connector_track_id),
                    candidate_track_id=UUID(candidate_track_id),
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        result = run_async(_unreject())
    except Exception as e:
        handle_cli_error(e, "Failed to unreject mapping candidate")

    console.print(
        f"[green]Withdrew rejection {result.connector_name}:{connector_track_id} "
        f"x {candidate_track_id}. The pair is a candidate again on the next "
        "resolution pass.[/green]"
    )
