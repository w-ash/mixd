"""CLI commands for playlists: in Mixd, on a service, and the links between them."""

from collections.abc import Mapping, Sequence
from typing import Annotated
from uuid import UUID

from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table
import typer

from src.application.use_cases.list_connector_playlists import (
    ConnectorPlaylistView,
    ListConnectorPlaylistsResult,
    run_list_connector_playlists,
)
from src.domain.entities.connector import ConnectorDescriptor
from src.domain.entities.playlist import Playlist
from src.domain.entities.playlist_assignment import (
    REPLACED_RATINGS,
    ReplacedRatings,
    as_replaced_ratings,
)
from src.domain.entities.playlist_link import SyncDirection
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import NotFoundError
from src.interface.cli.async_runner import run_async
from src.interface.cli.cli_helpers import (
    get_cli_user_id,
    handle_cli_error,
    pick_playlist_service,
    report_connector_batch_outcome,
    resolve_playlist_ref,
    resolve_track_ref,
)
from src.interface.cli.console import (
    GOLD,
    get_console,
    get_error_console,
)

console = get_console()
err_console = get_error_console()

# Create playlist data management app
app = typer.Typer(
    help="Manage stored playlists and data operations",
    no_args_is_help=True,
    rich_markup_mode="rich",
)


@app.command(name="list")
def list_playlists() -> None:
    """List all playlists stored in your local database.

    Shows playlist ID, name, description, and track count in a Rich table.
    """
    run_async(_list_stored_playlists())


@app.command()
def create(
    name: Annotated[str, typer.Option("--name", "-n", help="Playlist name")],
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="Playlist description"),
    ] = None,
) -> None:
    """Create a new empty playlist in your local database.

    Examples:
        mixd playlist create --name "My Playlist"
        mixd playlist create --name "Favorites" --description "Best tracks"
    """
    run_async(_create_playlist_async(name, description))


@app.command()
def update(
    playlist_id: Annotated[str, typer.Argument(help="Playlist UUID to update")],
    name: Annotated[
        str | None,
        typer.Option("--name", "-n", help="New playlist name"),
    ] = None,
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="New playlist description"),
    ] = None,
) -> None:
    """Update a playlist's name and/or description.

    Examples:
        mixd playlist update 5 --name "New Name"
        mixd playlist update 3 --description "Updated description"
    """
    if name is None and description is None:
        console.print(
            "[yellow]Nothing to update. Provide --name and/or --description.[/yellow]"
        )
        raise typer.Exit(0)
    run_async(_update_playlist_async(playlist_id, name, description))


@app.command()
def delete(
    playlist_id: Annotated[str, typer.Argument(help="Playlist UUID to delete")],
    force: Annotated[bool, typer.Option("--force", "-f")] = False,
) -> None:
    """Delete a playlist from your local database.

    Removes the playlist and all associated data permanently. This action
    cannot be undone. Use --force to skip confirmation prompt.

    Examples:
        mixd playlist delete 5
        mixd playlist delete 3 --force
    """
    run_async(_delete_playlist_async(playlist_id, force))


# ─── Manual track editing (add / remove / reorder) ───────────────────────────


@app.command(name="add-tracks")
def add_tracks(
    playlist: Annotated[str, typer.Argument(help="Playlist name or UUID")],
    tracks: Annotated[
        list[str],
        typer.Argument(help="Track name(s) or UUID(s) to append"),
    ],
) -> None:
    """Append one or more tracks to a playlist.

    Tracks land at the end, in the order given. Duplicates are allowed — adding
    a track already present adds it again (a separate membership).

    Examples:
        mixd playlist add-tracks "Road Trip" "Bohemian Rhapsody"
        mixd playlist add-tracks 0c3e... <track-uuid> <track-uuid>
    """
    # Resolve refs in the sync frame: the resolvers drive their own event loop.
    user_id = get_cli_user_id()
    target = resolve_playlist_ref(playlist, user_id=user_id)
    track_ids = [resolve_track_ref(ref, user_id=user_id).id for ref in tracks]
    run_async(_add_tracks_async(target.id, target.name, track_ids))


@app.command(name="remove-tracks")
def remove_tracks(
    playlist: Annotated[str, typer.Argument(help="Playlist name or UUID")],
    tracks: Annotated[
        list[str],
        typer.Argument(help="Track name(s) or UUID(s) to remove"),
    ],
) -> None:
    """Remove tracks from a playlist by track reference.

    Removes every entry matching each referenced track (both copies of a
    duplicated track). To change order instead, use ``mixd playlist reorder``.

    Examples:
        mixd playlist remove-tracks "Road Trip" "Old Song"
    """
    user_id = get_cli_user_id()
    target = resolve_playlist_ref(playlist, user_id=user_id)
    # id → display title, order-preserving and deduped by id, so we can name any
    # requested track that turns out not to be in the playlist.
    track_titles = {
        track.id: track.title
        for track in (resolve_track_ref(ref, user_id=user_id) for ref in tracks)
    }
    run_async(_remove_tracks_async(target.id, target.name, track_titles))


@app.command()
def reorder(
    playlist: Annotated[str, typer.Argument(help="Playlist name or UUID")],
    positions: Annotated[
        list[int],
        typer.Argument(
            help="Current 1-based positions in the new order (a permutation of 1..N)"
        ),
    ],
) -> None:
    """Reorder a playlist by listing its current positions in the new order.

    Pass every current position exactly once. Example: a 3-track playlist whose
    third track should come first becomes ``3 1 2``.

    Examples:
        mixd playlist reorder "Road Trip" 3 1 2
    """
    user_id = get_cli_user_id()
    target = resolve_playlist_ref(playlist, user_id=user_id)
    run_async(_reorder_async(target.id, target.name, positions))


async def _load_playlist_entries(playlist_id: UUID, user_id: str) -> Playlist:
    """Load a playlist with its full ordered entries (entry ids = DB ids)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.read_canonical_playlist import (
        ReadCanonicalPlaylistCommand,
        ReadCanonicalPlaylistUseCase,
    )

    result = await execute_use_case(
        lambda uow: ReadCanonicalPlaylistUseCase().execute(
            ReadCanonicalPlaylistCommand(user_id=user_id, playlist_id=str(playlist_id)),
            uow,
        ),
        user_id=user_id,
    )
    if result.playlist is None:
        raise NotFoundError(f"Playlist {playlist_id} not found")
    return result.playlist


async def _add_tracks_async(
    playlist_id: UUID, playlist_name: str, track_ids: list[UUID]
) -> None:
    """Append tracks to a playlist (raising body of add-tracks)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.add_playlist_tracks import (
        AddPlaylistTracksCommand,
        AddPlaylistTracksUseCase,
    )

    user_id = get_cli_user_id()
    try:
        result = await execute_use_case(
            lambda uow: AddPlaylistTracksUseCase().execute(
                AddPlaylistTracksCommand(
                    user_id=user_id, playlist_id=playlist_id, track_ids=track_ids
                ),
                uow,
            ),
            user_id=user_id,
        )
    except NotFoundError as e:
        err_console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1) from e
    except Exception as e:
        handle_cli_error(e, "Failed to add tracks")
    else:
        console.print(
            f"[green]✓ Added {result.added} track(s) to "
            f"[bold]{playlist_name}[/bold].[/green]"
        )


async def _removal_entry_ids(
    playlist_id: UUID, user_id: str, track_titles: dict[UUID, str]
) -> list[UUID]:
    """Map the requested tracks to playlist entry ids, narrating any no-ops.

    Warns by name about a requested track that resolved fine but isn't actually
    in this playlist — otherwise a partial match prints a success count that
    silently omits the no-op refs. Keeps the load + match logic out of the
    command's ``try`` clause (mirrors ``_reorder_entry_ids``).
    """
    playlist = await _load_playlist_entries(playlist_id, user_id)
    track_ids = set(track_titles)
    entry_ids = [
        entry.id
        for entry in playlist.entries
        if entry.track is not None and entry.track.id in track_ids
    ]
    matched_ids = {
        entry.track.id
        for entry in playlist.entries
        if entry.track is not None and entry.track.id in track_ids
    }
    unmatched = [title for tid, title in track_titles.items() if tid not in matched_ids]
    if unmatched:
        console.print(
            f"[yellow]Not in [bold]{playlist.name}[/bold], skipped: "
            f"{', '.join(unmatched)}.[/yellow]"
        )
    if not entry_ids:
        console.print("[yellow]No matching tracks in that playlist.[/yellow]")
    return entry_ids


async def _remove_tracks_async(
    playlist_id: UUID, playlist_name: str, track_titles: dict[UUID, str]
) -> None:
    """Remove every entry matching the given tracks (raising body of remove-tracks)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.remove_playlist_entries import (
        RemovePlaylistEntriesCommand,
        RemovePlaylistEntriesUseCase,
    )

    user_id = get_cli_user_id()
    try:
        entry_ids = await _removal_entry_ids(playlist_id, user_id, track_titles)
        if not entry_ids:
            return
        result = await execute_use_case(
            lambda uow: RemovePlaylistEntriesUseCase().execute(
                RemovePlaylistEntriesCommand(
                    user_id=user_id, playlist_id=playlist_id, entry_ids=entry_ids
                ),
                uow,
            ),
            user_id=user_id,
        )
    except NotFoundError as e:
        err_console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1) from e
    except Exception as e:
        handle_cli_error(e, "Failed to remove tracks")
    else:
        console.print(
            f"[green]✓ Removed {result.removed} track(s) from "
            f"[bold]{playlist_name}[/bold].[/green]"
        )


async def _reorder_entry_ids(
    playlist_id: UUID, user_id: str, positions: list[int]
) -> list[UUID]:
    """Validate positions are a full permutation and map them to entry ids.

    Raises ``typer.Exit(1)`` (after a user-facing message) when ``positions``
    isn't exactly 1..N — keeping the ``raise`` out of the command's try clause.
    """
    playlist = await _load_playlist_entries(playlist_id, user_id)
    expected = list(range(1, len(playlist.entries) + 1))
    if sorted(positions) != expected:
        err_console.print(
            f"[red]Error: positions must be a permutation of 1..{len(expected)} "
            f"(each current position exactly once).[/red]"
        )
        raise typer.Exit(1)
    return [playlist.entries[pos - 1].id for pos in positions]


async def _reorder_async(
    playlist_id: UUID, playlist_name: str, positions: list[int]
) -> None:
    """Apply a full-list reorder from 1-based positions (raising body of reorder)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.reorder_playlist_entries import (
        ReorderPlaylistEntriesCommand,
        ReorderPlaylistEntriesUseCase,
    )

    user_id = get_cli_user_id()
    try:
        entry_ids = await _reorder_entry_ids(playlist_id, user_id, positions)
        await execute_use_case(
            lambda uow: ReorderPlaylistEntriesUseCase().execute(
                ReorderPlaylistEntriesCommand(
                    user_id=user_id, playlist_id=playlist_id, entry_ids=entry_ids
                ),
                uow,
            ),
            user_id=user_id,
        )
    except typer.Exit:
        # The permutation-validation exit above is intentional — don't reclassify
        # it as an unexpected error.
        raise
    except NotFoundError as e:
        err_console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1) from e
    except Exception as e:
        handle_cli_error(e, "Failed to reorder playlist")
    else:
        console.print(
            f"[green]✓ Reordered [bold]{playlist_name}[/bold] "
            f"({len(positions)} tracks).[/green]"
        )


async def _list_stored_playlists_impl() -> None:
    """Fetch and render stored playlists (raising body of the list command)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.list_playlists import (
        ListPlaylistsCommand,
        ListPlaylistsUseCase,
    )

    user_id = get_cli_user_id()
    result = await execute_use_case(
        lambda uow: ListPlaylistsUseCase().execute(
            ListPlaylistsCommand(user_id=user_id), uow
        ),
        user_id=user_id,
    )

    if not result.has_playlists:
        console.print("[yellow]No playlists found in your database.[/yellow]")
        return

    # Display Rich table
    _display_playlists_table(result.playlists)


async def _list_stored_playlists() -> None:
    """List all stored playlists with metadata following DDD principles."""
    try:
        await _list_stored_playlists_impl()
    except Exception as e:
        handle_cli_error(e, "Failed to list playlists")


def _display_playlists_table(playlists: Sequence[Playlist]) -> None:
    """Display playlists in a Rich table format."""
    from src.config.settings import settings

    table = Table(
        title="Stored Playlists", show_header=True, header_style="bold magenta"
    )
    table.add_column("ID", style="cyan", no_wrap=True, justify="right")
    table.add_column(
        "Name", style="green", min_width=settings.cli.playlist_name_min_width
    )
    table.add_column(
        "Description",
        style="dim",
        max_width=settings.cli.playlist_description_max_width,
    )
    table.add_column("Tracks", style="yellow", justify="right")
    table.add_column("Last Updated", style=GOLD, no_wrap=True)

    for playlist in playlists:
        # Note: Domain entities don't expose timestamp fields by design
        # For CLI listing, we show track count as primary metadata
        updated_str = "N/A"

        # Truncate description if too long (using centralized settings)
        max_length = settings.cli.playlist_description_max_width
        truncation_length = settings.cli.playlist_description_truncation_length
        description = playlist.description or ""
        if len(description) > max_length:
            description = description[:truncation_length] + "..."

        table.add_row(
            str(playlist.id),
            playlist.name,
            description,
            str(len(playlist.tracks)),
            updated_str,
        )

    console.print(table)


async def _delete_playlist_impl(playlist_id: str, force: bool) -> None:
    """Confirm and delete a playlist (raising body of the delete command)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.delete_canonical_playlist import (
        DeleteCanonicalPlaylistCommand,
        DeleteCanonicalPlaylistUseCase,
    )
    from src.application.use_cases.read_canonical_playlist import (
        ReadCanonicalPlaylistCommand,
        ReadCanonicalPlaylistUseCase,
    )

    user_id = get_cli_user_id()

    # Step 1: Fetch playlist info for confirmation prompt
    try:
        read_result = await execute_use_case(
            lambda uow: ReadCanonicalPlaylistUseCase().execute(
                ReadCanonicalPlaylistCommand(
                    user_id=user_id,
                    playlist_id=str(playlist_id),
                ),
                uow,
            ),
            user_id=user_id,
        )
        playlist = read_result.playlist
    except Exception as e:
        err_console.print(
            f"[red]Error: Playlist with ID {playlist_id} not found.[/red]"
        )
        raise typer.Exit(1) from e

    if not playlist:
        err_console.print(
            f"[red]Error: Playlist with ID {playlist_id} not found.[/red]"
        )
        raise typer.Exit(1)

    # Step 2: Confirmation unless forced
    if not force:
        console.print(
            Panel.fit(
                f"[bold]{playlist.name}[/bold]\n"
                f"[dim]{playlist.description or 'No description'}[/dim]\n"
                f"[cyan]Tracks: [bold]{len(playlist.tracks)}[/bold][/cyan]",
                title="[bold red]⚠️  Delete Playlist[/bold red]",
                border_style="red",
            )
        )

        if not Confirm.ask(
            "[bold red]Are you sure you want to delete this playlist?[/bold red]\n"
            "[dim]This action cannot be undone.[/dim]"
        ):
            console.print("[yellow]Delete cancelled.[/yellow]")
            return

    # Step 3: Delete via use case
    delete_result = await execute_use_case(
        lambda uow: DeleteCanonicalPlaylistUseCase().execute(
            DeleteCanonicalPlaylistCommand(
                user_id=user_id,
                playlist_id=str(playlist_id),
                force_delete=force,
            ),
            uow,
        ),
        user_id=user_id,
    )

    console.print(
        Panel.fit(
            "[bold green]✓ Playlist Deleted[/bold green]\n"
            f"[cyan]Name:[/cyan] {delete_result.deleted_playlist_name}\n"
            f"[cyan]ID:[/cyan] {delete_result.deleted_playlist_id}",
            title="[bold green]🗑️  Deletion Complete[/bold green]",
            border_style="green",
        )
    )


async def _delete_playlist_async(playlist_id: str, force: bool) -> None:
    """Delete a playlist with confirmation unless forced."""
    try:
        await _delete_playlist_impl(playlist_id, force)
    except typer.Exit:
        raise
    except Exception as e:
        handle_cli_error(e, "Failed to delete playlist")


async def _create_playlist_impl(name: str, description: str | None) -> None:
    """Create an empty playlist (raising body of the create command)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.create_canonical_playlist import (
        CreateCanonicalPlaylistCommand,
        CreateCanonicalPlaylistUseCase,
    )

    user_id = get_cli_user_id()
    command = CreateCanonicalPlaylistCommand(
        user_id=user_id, name=name, description=description
    )
    result = await execute_use_case(
        lambda uow: CreateCanonicalPlaylistUseCase().execute(command, uow),
        user_id=user_id,
    )

    console.print(
        Panel.fit(
            f"[bold green]Playlist Created[/bold green]\n"
            f"[cyan]ID:[/cyan] {result.playlist.id}\n"
            f"[cyan]Name:[/cyan] {result.playlist.name}",
            title="[bold green]Playlist Created[/bold green]",
            border_style="green",
        )
    )


async def _create_playlist_async(name: str, description: str | None) -> None:
    """Create a new empty playlist via use case."""
    try:
        await _create_playlist_impl(name, description)
    except Exception as e:
        handle_cli_error(e, "Failed to create playlist")


async def _update_playlist_impl(
    playlist_id: str, name: str | None, description: str | None
) -> None:
    """Update playlist metadata (raising body of the update command)."""
    from src.application.runner import execute_use_case
    from src.application.use_cases.update_canonical_playlist import (
        UpdateCanonicalPlaylistCommand,
        UpdateCanonicalPlaylistUseCase,
    )
    from src.domain.entities.track import TrackList

    user_id = get_cli_user_id()
    command = UpdateCanonicalPlaylistCommand(
        user_id=user_id,
        playlist_id=str(playlist_id),
        new_tracklist=TrackList(),
        playlist_name=name,
        playlist_description=description,
    )
    result = await execute_use_case(
        lambda uow: UpdateCanonicalPlaylistUseCase().execute(command, uow),
        user_id=user_id,
    )

    console.print(
        Panel.fit(
            f"[bold green]Playlist Updated[/bold green]\n"
            f"[cyan]ID:[/cyan] {result.playlist.id}\n"
            f"[cyan]Name:[/cyan] {result.playlist.name}",
            title="[bold green]Playlist Updated[/bold green]",
            border_style="green",
        )
    )


async def _update_playlist_async(
    playlist_id: str, name: str | None, description: str | None
) -> None:
    """Update playlist metadata via use case."""
    try:
        await _update_playlist_impl(playlist_id, name, description)
    except Exception as e:
        handle_cli_error(e, "Failed to update playlist")


# ---------------------------------------------------------------------------
# Playlist Link Commands
# ---------------------------------------------------------------------------


@app.command(name="links")
def list_links(
    playlist_id: Annotated[str, typer.Argument(help="Playlist UUID")],
) -> None:
    """List connector links for a playlist."""
    from uuid import UUID

    async def _list():
        from src.application.runner import execute_use_case
        from src.application.use_cases.list_playlist_links import (
            ListPlaylistLinksCommand,
            ListPlaylistLinksUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: ListPlaylistLinksUseCase().execute(
                ListPlaylistLinksCommand(
                    user_id=user_id, playlist_id=UUID(playlist_id)
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        result = run_async(_list())
    except Exception as e:
        handle_cli_error(e, "Failed to list links")

    if not result.links:
        console.print("[yellow]No connector links for this playlist.[/yellow]")
        return

    table = Table(title="Playlist Links", show_header=True, header_style="bold magenta")
    table.add_column("Link ID", style="cyan", no_wrap=True)
    table.add_column("Connector")
    table.add_column("External ID", style="dim")
    table.add_column("Direction")
    table.add_column("Status")
    table.add_column("Last Sync", style="dim")

    for link in result.links:
        table.add_row(
            str(link.id),
            link.connector_name,
            link.connector_playlist_identifier,
            str(link.sync_direction.value),
            str(link.sync_status.value),
            str(link.last_synced) if link.last_synced else "Never",
        )

    console.print(table)


@app.command(name="link")
def create_link(
    playlist_id: Annotated[str, typer.Argument(help="Playlist UUID")],
    connector: Annotated[
        str, typer.Option("--connector", "-c", help="The service of the playlist")
    ],
    external_id: Annotated[
        str, typer.Option("--playlist-id", help="External playlist ID")
    ],
    direction: Annotated[
        SyncDirection,
        typer.Option(
            "--direction",
            "-d",
            help="Which side changes: 'pull' brings the service's changes to Mixd, "
            "'push' sends Mixd's to the service.",
        ),
    ] = SyncDirection.PULL,
) -> None:
    """Link a playlist to an external connector playlist."""
    from uuid import UUID

    async def _create():
        from src.application.runner import execute_use_case
        from src.application.use_cases.create_playlist_link import (
            CreatePlaylistLinkCommand,
            CreatePlaylistLinkUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: CreatePlaylistLinkUseCase().execute(
                CreatePlaylistLinkCommand(
                    user_id=user_id,
                    playlist_id=UUID(playlist_id),
                    connector=connector,
                    connector_playlist_identifier=ConnectorPlaylistIdentifier(
                        external_id
                    ),
                    sync_direction=direction,
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        result = run_async(_create())
    except Exception as e:
        handle_cli_error(e, "Failed to create link")

    console.print(
        f"[green]Linked[/green] playlist {playlist_id} to {connector}:{external_id} "
        f"(direction: {direction.value}, link ID: {result.link.id})"
    )


@app.command(name="unlink")
def delete_link(
    link_id: Annotated[str, typer.Argument(help="Link UUID to remove")],
) -> None:
    """Remove a connector link from a playlist."""
    from uuid import UUID

    async def _delete():
        from src.application.runner import execute_use_case
        from src.application.use_cases.delete_playlist_link import (
            DeletePlaylistLinkCommand,
            DeletePlaylistLinkUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: DeletePlaylistLinkUseCase().execute(
                DeletePlaylistLinkCommand(user_id=user_id, link_id=UUID(link_id)),
                uow,
            ),
            user_id=user_id,
        )

    try:
        run_async(_delete())
    except Exception as e:
        handle_cli_error(e, "Failed to delete link")

    console.print(f"[green]Removed link {link_id}[/green]")


@app.command(name="sync")
def sync_link(
    link_id: Annotated[str, typer.Argument(help="Link UUID to sync")],
    direction: Annotated[
        SyncDirection | None,
        typer.Option(
            "--direction",
            help="Which side changes this time. Omit to use the link's own direction.",
        ),
    ] = None,
    confirm: Annotated[
        bool,
        typer.Option(
            "--confirm",
            help="Confirm a destructive sync (one that removes many tracks)",
        ),
    ] = False,
) -> None:
    """Sync a linked playlist with its external connector."""
    from uuid import UUID

    from src.domain.exceptions import ConfirmationRequiredError

    async def _sync():
        from src.application.runner import execute_use_case
        from src.application.use_cases.sync_playlist_link import (
            SyncPlaylistLinkCommand,
            SyncPlaylistLinkUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: SyncPlaylistLinkUseCase().execute(
                SyncPlaylistLinkCommand(
                    user_id=user_id,
                    link_id=UUID(link_id),
                    direction_override=direction,
                    confirmed=confirm,
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        result = run_async(_sync())
    except ConfirmationRequiredError as e:
        # Two-step destructive confirm: show what would be removed + how to proceed.
        _render_destructive_sync_warning(e, link_id, direction)
        raise typer.Exit(1) from e
    except Exception as e:
        handle_cli_error(e, "Sync failed")

    summary = f"added: {result.tracks_added}, removed: {result.tracks_removed}"
    if result.tracks_unmatched:
        # Warm-gold, paired with text (never colour alone) — no connector match.
        summary += f", [yellow]{result.tracks_unmatched} unmatched[/yellow]"
    console.print(f"[green]Sync complete[/green] — {summary}")


def _render_destructive_sync_warning(
    exc: object, link_id: str, direction: SyncDirection | None
) -> None:
    """Render the destructive-sync confirmation prompt (the CLI's 409 equivalent)."""
    removals = getattr(exc, "removals", 0)
    total = getattr(exc, "total", 0)
    remaining = getattr(exc, "remaining", 0)
    rerun = f"mixd playlist sync {link_id}"
    if direction is not None:
        rerun += f" --direction {direction.value}"
    rerun += " --confirm"
    console.print(
        Panel.fit(
            f"This sync would remove [bold]{removals}[/bold] of {total} tracks "
            f"({remaining} would remain).\n\n{exc}\n\n"
            f"[dim]Re-run to proceed:[/dim] [cyan]{rerun}[/cyan]",
            title="[bold red]⚠️  Destructive Sync[/bold red]",
            border_style="red",
        )
    )


@app.command(name="browse")
def browse_playlists(
    connector: Annotated[
        str | None,
        typer.Option(
            "--connector", "-c", help="The service. Needed if you connected several."
        ),
    ] = None,
    refresh: Annotated[
        bool,
        typer.Option("--refresh", help="Ask the service again instead of the cache"),
    ] = False,
    not_imported: Annotated[
        bool,
        typer.Option(
            "--not-imported", help="Show only playlists not yet imported into Mixd"
        ),
    ] = False,
    search: Annotated[
        str | None,
        typer.Option("--search", help="Filter by substring match on playlist name"),
    ] = None,
) -> None:
    """Browse your playlists on a service, with their import status.

    Examples:
        mixd playlist browse
        mixd playlist browse --connector spotify --not-imported
        mixd playlist browse --search chill
        mixd playlist browse --refresh
    """
    service = pick_playlist_service(connector)
    result = _list_playlists(service, refresh=refresh)

    views = result.playlists
    if not_imported:
        views = [v for v in views if v.import_status == "not_imported"]
    if search:
        needle = search.casefold()
        views = [v for v in views if needle in v.name.casefold()]

    if not views:
        console.print(f"[yellow]No matching {service.display_name} playlists.[/yellow]")
        return

    table = Table(
        title=f"{service.display_name} Playlists "
        f"({'cached' if result.from_cache else 'refreshed'})",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("Name", style="green")
    table.add_column("Tracks", style="yellow", justify="right")
    table.add_column("Owner", style="dim")
    table.add_column("Status", style="cyan")
    table.add_column("ID", style="dim")

    for v in views:
        table.add_row(
            v.name,
            "-" if v.track_count is None else str(v.track_count),
            v.owner or "—",
            v.import_status + (", read only" if v.accessible and not v.can_add else ""),
            v.connector_playlist_identifier,
        )
    console.print(table)


def _list_playlists(
    service: ConnectorDescriptor, *, refresh: bool = False
) -> ListConnectorPlaylistsResult:
    """The user's playlists on a service, from the cache unless ``refresh``."""
    try:
        return run_async(
            run_list_connector_playlists(
                user_id=get_cli_user_id(),
                connector_name=service.name,
                force_refresh=refresh,
            )
        )
    except Exception as e:
        handle_cli_error(e, f"Failed to list {service.display_name} playlists")


def _names_by_id(views: Sequence[ConnectorPlaylistView]) -> dict[str, str]:
    """What a name can mean. One that is gone from the account goes by its ID."""
    return {
        v.connector_playlist_identifier: (
            v.name if v.accessible else v.connector_playlist_identifier
        )
        for v in views
    }


def _resolve_playlist_refs(
    refs: Sequence[str],
    names_by_id: Mapping[str, str],
) -> tuple[list[str], list[str]]:
    """Resolve CLI refs to ``connector_playlist_identifier`` values.

    A ref is either the service's exact identifier or a case-insensitive match
    on the playlist name (exact first, then
    substring). Returns ``(resolved_ids, errors)`` — errors are
    human-readable strings the caller emits via the error console.
    """
    cased = [(ident, name, name.casefold()) for ident, name in names_by_id.items()]
    resolved: list[str] = []
    errors: list[str] = []

    for ref in refs:
        if ref in names_by_id:
            resolved.append(ref)
            continue

        needle = ref.casefold()
        exact = [(i, n) for i, n, c in cased if c == needle]
        matches = exact or [(i, n) for i, n, c in cased if needle in c]

        if not matches:
            errors.append(f"No playlist matching '{ref}'")
        elif len(matches) > 1:
            shown = ", ".join(f"'{n}'" for _, n in matches[:5])
            errors.append(
                f"'{ref}' matches multiple playlists ({shown}) — "
                "pass the ID to disambiguate"
            )
        else:
            resolved.append(matches[0][0])

    return resolved, errors


@app.command(name="import")
def import_playlists(
    refs: Annotated[
        list[str] | None,
        typer.Argument(help="Playlist IDs or names (omit with --all)"),
    ] = None,
    connector: Annotated[
        str | None,
        typer.Option(
            "--connector", "-c", help="The service. Needed if you connected several."
        ),
    ] = None,
    all_not_imported: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Import all playlists (combine with --not-imported to skip existing)",
        ),
    ] = False,
    not_imported: Annotated[
        bool,
        typer.Option(
            "--not-imported",
            help="Restrict --all to playlists not yet imported into Mixd",
        ),
    ] = False,
    refresh: Annotated[
        bool,
        typer.Option(
            "--refresh",
            help="Ask the service again, even if nothing changed there",
        ),
    ] = False,
) -> None:
    """Import one or more playlists from a service into Mixd.

    Examples:
        mixd playlist import "Chill Vibes"
        mixd playlist import "Chill" "Workout" --connector spotify
        mixd playlist import --all --not-imported
        mixd playlist import "Chill Vibes" --refresh

    An import always changes Mixd. To send Mixd's changes to the service, link the
    playlist (``mixd playlist link``) and ``mixd playlist sync --direction push``.
    """
    if not all_not_imported and not refs:
        raise typer.BadParameter(
            "Provide one or more playlist IDs/names, or pass --all"
        )

    from src.application.use_cases.import_connector_playlist_as_canonical import (
        run_import_connector_playlists_as_canonical,
    )

    service = pick_playlist_service(connector)
    # A playlist that is new at the service is only found by a new listing.
    listing = _list_playlists(service, refresh=refresh)

    views = listing.playlists

    if all_not_imported:
        target_views = [
            v
            for v in views
            if v.accessible and (not not_imported or v.import_status == "not_imported")
        ]
        resolved_ids = [v.connector_playlist_identifier for v in target_views]
        if not resolved_ids:
            console.print(
                f"[yellow]No {service.display_name} playlists matched the import "
                "criteria.[/yellow]"
            )
            return
        console.print(
            f"[cyan]Importing {len(resolved_ids)} playlists from "
            f"{service.display_name}...[/cyan]"
        )
    else:
        names_by_id = _names_by_id(views)
        resolved_ids, errors = _resolve_playlist_refs(refs or [], names_by_id)
        for err in errors:
            err_console.print(f"[red]{err}[/red]")
        if not resolved_ids:
            raise typer.Exit(1)

    typed_resolved_ids = [ConnectorPlaylistIdentifier(x) for x in resolved_ids]
    try:
        result = run_async(
            run_import_connector_playlists_as_canonical(
                user_id=get_cli_user_id(),
                connector_name=service.name,
                connector_playlist_identifiers=typed_resolved_ids,
                # Import always pulls (external → canonical); the link's standing
                # direction governs later syncs. Wrapper default is PULL.
                force=refresh,
            )
        )
    except Exception as e:
        handle_cli_error(e, "Import failed")

    report_connector_batch_outcome(
        [(str(f.connector_playlist_identifier), f.message) for f in result.failed],
        succeeded=len(result.succeeded),
        skipped=len(result.skipped_unchanged),
        title=f"{service.display_name} Import",
    )


@app.command(name="refresh")
def refresh_playlist(
    ref: Annotated[
        str,
        typer.Argument(
            help="Playlist ID or name (single playlist; bulk variant unscheduled)"
        ),
    ],
    connector: Annotated[
        str | None,
        typer.Option(
            "--connector", "-c", help="The service. Needed if you connected several."
        ),
    ] = None,
    refresh: Annotated[
        bool,
        typer.Option(
            "--refresh",
            help="Force re-fetch even when the cached snapshot is fresh",
        ),
    ] = False,
) -> None:
    """Refresh ONE playlist's cache without forking into Mixd.

    Lighter-weight than ``import`` — only updates the cached
    ``DBConnectorPlaylist`` row; never creates a canonical Playlist or
    PlaylistLink. Useful for keeping the picker / preview state up to
    date before a downstream mapping flow.

    Examples:
        mixd playlist refresh "Chill Vibes"
        mixd playlist refresh "Chill Vibes" --connector spotify --refresh
    """
    from src.application.use_cases.refresh_connector_playlists import (
        run_refresh_connector_playlists,
    )

    service = pick_playlist_service(connector)
    # --refresh means "I know that it changed there", so a new playlist must resolve.
    listing = _list_playlists(service, refresh=refresh)

    names_by_id = _names_by_id(listing.playlists)
    resolved_ids, errors = _resolve_playlist_refs([ref], names_by_id)
    for err in errors:
        err_console.print(f"[red]{err}[/red]")
    if not resolved_ids:
        raise typer.Exit(1)

    typed_resolved_ids = [ConnectorPlaylistIdentifier(x) for x in resolved_ids]
    try:
        result = run_async(
            run_refresh_connector_playlists(
                user_id=get_cli_user_id(),
                connector_name=service.name,
                connector_playlist_identifiers=typed_resolved_ids,
                force=refresh,
            )
        )
    except Exception as e:
        handle_cli_error(e, "Refresh failed")

    report_connector_batch_outcome(
        [(str(f.connector_playlist_identifier), f.message) for f in result.failed],
        succeeded=len(result.succeeded),
        skipped=len(result.skipped_unchanged),
        title=f"{service.display_name} Refresh",
    )


# ---------------------------------------------------------------------------
# Playlist rules
# ---------------------------------------------------------------------------


@app.command(name="assign")
def assign_playlist(
    playlist_ref: Annotated[
        str, typer.Argument(help="ID or part of the name of a playlist on a service")
    ],
    action: Annotated[
        str,
        typer.Option(
            "--action", "-a", help="set_preference or add_tag", show_default=False
        ),
    ],
    value: Annotated[
        str,
        typer.Option(
            "--value", "-v", help="star/yah/hmm/skip/nah (preference) or tag string"
        ),
    ],
    connector: Annotated[
        str | None,
        typer.Option(
            "--connector", "-c", help="The service. Needed if you connected several."
        ),
    ] = None,
    replaced_ratings: Annotated[
        str | None,
        typer.Option(
            "--replaced-ratings",
            help="For the songs that a replaced rating rule rated: change or keep. "
            "Without it, the command asks.",
        ),
    ] = None,
) -> None:
    """Give a playlist on a service a rule: its songs get a tag or a rating.

    ``mixd sync run <service>:playlist_rules`` applies it, to the songs that are
    there and to those that you add later. A new rating rule replaces the playlist's
    old one, and you choose what happens to the songs that the old one rated.

    Examples:
        mixd playlist assign "Chill Vibes" --action add_tag --value "mood:chill"
        mixd playlist assign "Starred" --action set_preference --value star
        mixd playlist assign "Starred" -a set_preference -v yah --replaced-ratings keep
    """
    from src.interface.cli.cli_helpers import (
        validate_assignment_action,
        validate_assignment_action_value,
    )

    action_type = validate_assignment_action(action)
    canonical_value = validate_assignment_action_value(value, action_type=action_type)
    try:
        choice = as_replaced_ratings(replaced_ratings) if replaced_ratings else None
    except ValueError as e:
        raise typer.BadParameter("--replaced-ratings must be change or keep") from e

    cp_id = _resolve_connector_playlist_id(playlist_ref, connector)
    if action_type == "set_preference":
        choice = _choose_for_replaced(cp_id, canonical_value, choice)

    from src.application.use_cases.create_playlist_assignments import (
        run_create_playlist_assignments,
    )

    try:
        result = run_async(
            run_create_playlist_assignments(
                user_id=get_cli_user_id(),
                connector_playlist_ids=[cp_id],
                action_type=action_type,
                raw_action_value=canonical_value,
                replaced_ratings=choice,
            )
        )
    except Exception as e:
        handle_cli_error(e, "Failed to add the rule")

    if result.created:
        console.print(
            f"[green]Added the rule[/green] {playlist_ref} → "
            f"{action_type}={canonical_value}. Run "
            f"`mixd sync run {result.service}:playlist_rules` to apply it."
        )
        if result.changed_count:
            console.print(f"Songs changed to {canonical_value}: {result.changed_count}")
    else:
        console.print(
            f"[dim]The rule {action_type}={canonical_value} is there already[/dim]"
        )


def _choose_for_replaced(
    connector_playlist_id: UUID, rating: str, choice: ReplacedRatings | None
) -> ReplacedRatings | None:
    """Say which rating rule the new one replaces, and ask what happens to its songs."""
    from src.application.use_cases.preview_playlist_assignments import (
        run_preview_playlist_assignments,
    )

    try:
        replaced = run_async(
            run_preview_playlist_assignments(
                get_cli_user_id(), [connector_playlist_id], rating
            )
        )
    except Exception as e:
        handle_cli_error(e, "Failed to look up the playlist's rules")
    for rule in replaced.replaces:
        console.print(
            f"This replaces the rule set_preference={rule.action_value} of "
            f"{rule.playlist_name}. Songs that still have its rating: "
            f"{replaced.song_count}"
        )
    if not replaced.song_count or choice is not None:
        return choice
    console.print(
        f"Change them to {rating} too, also if that is lower, or keep them? Ratings by "
        "hand stay in both cases, and no like is taken back at a service."
    )
    return as_replaced_ratings(
        Prompt.ask(" or ".join(REPLACED_RATINGS), choices=list(REPLACED_RATINGS))
    )


@app.command(name="unassign")
def unassign_playlist(
    playlist_ref: Annotated[
        str, typer.Argument(help="ID or part of the name of a playlist on a service")
    ],
    action: Annotated[
        str, typer.Option("--action", "-a", help="set_preference or add_tag")
    ],
    value: Annotated[
        str, typer.Option("--value", "-v", help="The action value to remove")
    ],
    connector: Annotated[
        str | None,
        typer.Option(
            "--connector", "-c", help="The service. Needed if you connected several."
        ),
    ] = None,
) -> None:
    """Remove a rule from a playlist on a service.

    The ratings and tags that it gave stay.

    Examples:
        mixd playlist unassign "Chill Vibes" --action add_tag --value "mood:chill"
    """
    from src.interface.cli.cli_helpers import (
        validate_assignment_action,
        validate_assignment_action_value,
    )

    action_type = validate_assignment_action(action)
    canonical_value = validate_assignment_action_value(value, action_type=action_type)

    cp_id = _resolve_connector_playlist_id(playlist_ref, connector, gone_too=True)

    from src.application.runner import execute_use_case
    from src.application.use_cases.delete_playlist_assignment import (
        DeletePlaylistAssignmentCommand,
        DeletePlaylistAssignmentUseCase,
    )

    user_id = get_cli_user_id()
    from src.domain.repositories.uow import UnitOfWorkProtocol

    async def _find_and_delete(uow: UnitOfWorkProtocol) -> tuple[bool, str | None]:
        async with uow:
            repo = uow.get_playlist_assignment_repository()
            assignments = await repo.list_for_connector_playlist(cp_id, user_id=user_id)
            match = next(
                (
                    a
                    for a in assignments
                    if a.action_type == action_type
                    and a.action_value == canonical_value
                ),
                None,
            )
            if match is None:
                return False, None
            cmd = DeletePlaylistAssignmentCommand(
                user_id=user_id, assignment_id=match.id
            )
            deleted_result = await DeletePlaylistAssignmentUseCase().execute(cmd, uow)
            return deleted_result.deleted, str(match.id)

    try:
        deleted, assignment_id = run_async(
            execute_use_case(_find_and_delete, user_id=user_id)
        )
    except Exception as e:
        handle_cli_error(e, "Failed to remove the rule")

    if deleted:
        console.print(
            f"[green]Removed the rule[/green] {action_type}={canonical_value} "
            f"({assignment_id})"
        )
    else:
        console.print(f"[yellow]No such rule:[/yellow] {action_type}={canonical_value}")


def _resolve_connector_playlist_id(
    ref: str, connector: str | None, *, gone_too: bool = False
) -> UUID:
    """Resolve a playlist's ID on its service, or a part of its name, to the
    ``DBConnectorPlaylist`` UUID, via the cached browser listing.

    With ``gone_too``, a name that fits no playlist of the account can be the name of
    one that is gone.
    """
    views = _list_playlists(pick_playlist_service(connector)).playlists
    resolved_ids, errors = _resolve_playlist_refs([ref], _names_by_id(views))
    if errors and gone_too:
        every_name = {v.connector_playlist_identifier: v.name for v in views}
        resolved_ids, errors = _resolve_playlist_refs([ref], every_name)
    if errors:
        raise typer.BadParameter(errors[0])

    db_id_by_identifier = {
        v.connector_playlist_identifier: v.connector_playlist_db_id for v in views
    }
    return db_id_by_identifier[resolved_ids[0]]


@app.command(name="sync-preview")
def sync_preview(
    link_id: Annotated[str, typer.Argument(help="Link UUID to preview")],
    direction: Annotated[
        SyncDirection | None,
        typer.Option(
            "--direction",
            help="Preview this direction. Omit to use the link's own direction.",
        ),
    ] = None,
) -> None:
    """Preview what a sync would do without making changes."""
    from uuid import UUID

    async def _preview():
        from src.application.runner import execute_use_case
        from src.application.use_cases.preview_playlist_sync import (
            PreviewPlaylistSyncCommand,
            PreviewPlaylistSyncUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: PreviewPlaylistSyncUseCase().execute(
                PreviewPlaylistSyncCommand(
                    user_id=user_id,
                    link_id=UUID(link_id),
                    direction_override=direction,
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        result = run_async(_preview())
    except Exception as e:
        handle_cli_error(e, "Preview failed")

    body = (
        f"[cyan]Direction:[/cyan] {result.direction.value}\n"
        f"[cyan]To add:[/cyan] {result.tracks_to_add}\n"
        f"[cyan]To remove:[/cyan] {result.tracks_to_remove}\n"
        f"[cyan]Unchanged:[/cyan] {result.tracks_unchanged}"
    )
    if result.safety_flagged:
        # Surface the destructive-guard warning so preview and the sync gate agree.
        body += f"\n\n[bold red]⚠️  {result.safety_message}[/bold red]"
        body += "\n[dim]Run sync with --confirm to proceed.[/dim]"
    console.print(Panel.fit(body, title="[bold]Sync Preview[/bold]"))


@app.command(name="repair")
def repair_unresolved(
    playlist_ref: Annotated[
        str, typer.Argument(help="Playlist UUID or name with unresolved tracks")
    ],
) -> None:
    """Re-resolve a playlist's unresolved tracks against newly-available mappings.

    DB-only and idempotent: fills in tracks that now have a match (e.g. after a
    match-review or metadata enrichment) without re-fetching from the connector.
    """

    async def _repair(playlist_id: UUID):
        from src.application.runner import execute_use_case
        from src.application.use_cases.repair_unresolved_entries import (
            RepairUnresolvedEntriesCommand,
            RepairUnresolvedEntriesUseCase,
        )

        user_id = get_cli_user_id()
        return await execute_use_case(
            lambda uow: RepairUnresolvedEntriesUseCase().execute(
                RepairUnresolvedEntriesCommand(
                    user_id=user_id, playlist_id=playlist_id
                ),
                uow,
            ),
            user_id=user_id,
        )

    try:
        playlist = resolve_playlist_ref(playlist_ref, user_id=get_cli_user_id())
        result = run_async(_repair(playlist.id))
    except typer.BadParameter:
        raise  # Typer renders the clean one-liner (exit 2).
    except Exception as e:
        handle_cli_error(e, "Repair failed")

    if result.repaired == 0 and result.still_unresolved == 0:
        console.print("[green]Nothing to repair — all tracks resolved.[/green]")
        return

    parts = [f"[green]Repaired {result.repaired}[/green] track(s)"]
    if result.still_unresolved:
        # Warm-gold, paired with text — still no mapping for these.
        parts.append(f"[yellow]{result.still_unresolved} still unresolved[/yellow]")
    console.print(" · ".join(parts))
