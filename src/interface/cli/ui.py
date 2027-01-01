"""CLI output formatting utilities using Rich tables and markup."""

import json
from typing import Literal
from uuid import UUID

from rich.markup import escape
from rich.table import Table
import typer

from src.domain.entities import OperationResult
from src.domain.entities.summary_metrics import SummaryMetricFormat
from src.interface.cli.console import (
    GOLD,
    get_console,
    get_error_console,
    print_brand_title,
)
from src.interface.text import humanize_identifier

console = get_console()
err_console = get_error_console()


def _format_metric_value(value: float, format: SummaryMetricFormat) -> str:
    """Format metric value based on format hint.

    Args:
        value: The metric value to format
        format: Format type ("count", "percent", "duration")

    Returns:
        Formatted string representation of the value
    """
    match format:
        case "percent":
            return f"{value:.1f}%"
        case "duration":
            return f"{value:.1f}s"
        case "count":
            return (
                str(int(value))
                if isinstance(value, float) and value.is_integer()
                else str(value)
            )


def _is_play_import_operation(result: OperationResult) -> bool:
    """Check if this is a play import operation that shouldn't show track details."""
    operation_name = result.operation_name or ""
    return any(
        keyword in operation_name.lower()
        for keyword in ["spotify import", "lastfm import", "play import"]
    )


def display_operation_result(
    result: OperationResult,
    output_format: Literal["table", "json"] = "table",
    title: str | None = None,
    next_step_message: str | None = None,
) -> None:
    """Display operation result in the specified format.

    This is the unified display function that handles all operation results,
    providing rich formatting for workflow results with track listings and metrics.

    Args:
        result: The operation result to display
        output_format: Format to use ("table" or "json")
        title: Optional title override
        next_step_message: Optional follow-up message
    """
    if output_format == "json":
        _display_json_result(result)
    else:
        _display_table_result(result, title, next_step_message)


def display_sync_result(result: OperationResult, title: str | None = None) -> None:
    """Show what a sync did. If it reports a failure, say why and exit with code 1.

    Raises:
        typer.Exit: If the result is a failure, also one that saved something.
    """
    display_operation_result(result, title=title)
    if result.is_failure:
        reason = result.failure_message or "Not everything could be synced"
        err_console.print(f"[red]Error: {escape(reason)}[/red]")
        raise typer.Exit(1)


def _display_table_result(
    result: OperationResult,
    title: str | None = None,
    next_step_message: str | None = None,
) -> None:
    """Display result as formatted tables with summary metrics and track details."""
    display_title = title or result.operation_name or "Operation Results"
    print_brand_title(display_title)

    console.print(_render_summary_table(result))

    # Track details table if we have tracks - skip for play import operations
    if result.tracks and not _is_play_import_operation(result):
        console.print()
        console.print(_render_track_details_table(result))

    # Next step message
    if next_step_message:
        console.print(f"\n[yellow]{next_step_message}[/yellow]")

    console.print()


def _render_summary_table(result: OperationResult) -> Table:
    """Build the borderless summary-metrics table (label → value, plus duration)."""
    summary_table = Table(show_header=False, box=None, padding=(0, 2))
    summary_table.add_column(style="cyan")
    summary_table.add_column(style="green bold")

    # Display all summary metrics in sorted order (by significance)
    for metric in result.summary_metrics.sorted():
        formatted_value = _format_metric_value(metric.value, metric.format)
        summary_table.add_row(metric.label, formatted_value)

    # Add execution time if present
    if result.execution_time > 0:
        summary_table.add_row("Duration", f"{result.execution_time:.1f}s")

    return summary_table


def _format_metric_cell(raw_value: object, *, is_fresh: bool) -> str:
    """Format one per-track metric cell, dimming cached (non-fresh) values.

    Floats render as their integer part (metric columns are whole counts);
    cached values are wrapped in ``[dim]…[/dim]`` so freshly-fetched metrics
    stand out from ones served from cache.
    """
    if raw_value is None:
        return "—"
    match raw_value:
        case int() as num:
            formatted = str(num)
        case float() as num:
            formatted = f"{int(num)}"
        case _:
            formatted = str(raw_value)
    return formatted if is_fresh else f"[dim]{formatted}[/dim]"


def _render_track_details_table(result: OperationResult) -> Table:
    """Build the track-details table, owning metric columns + fresh/cached styling."""
    details_table = Table(title="Track Details")
    details_table.add_column("#", style="dim", justify="right")
    details_table.add_column("Artist", style="cyan")
    details_table.add_column("Track", style="green")
    details_table.add_column("Source", style=GOLD)

    # Add metric columns - sorted for consistent display
    metric_columns = sorted(result.metrics.keys()) if result.metrics else []
    for metric_name in metric_columns:
        display_name = humanize_identifier(metric_name)
        details_table.add_column(display_name, style="yellow", justify="right")

    # Get fresh metric IDs from tracklist metadata (for cached vs fresh styling)
    fresh_metric_ids: dict[str, list[UUID]] = (
        result.tracklist.metadata.get("fresh_metric_ids", {})
        if result.tracklist
        else {}
    )
    track_sources = (
        result.tracklist.metadata.get("track_sources", {}) if result.tracklist else {}
    )

    # Add track rows
    for i, track in enumerate(result.tracks, 1):
        artist_name = track.artists[0].credited_name if track.artists else "Unknown"

        # Get source information from tracklist metadata
        source_info = "Unknown"
        if track.id and track.id in track_sources:
            source_info = track_sources[track.id].get("playlist_name", "Unknown")

        row: list[str] = [str(i), artist_name, track.title, source_info]

        # Add metric values for this track
        for metric_name in metric_columns:
            raw_value = result.get_metric(track.id, metric_name)
            is_fresh = track.id in fresh_metric_ids.get(metric_name, [])
            row.append(_format_metric_cell(raw_value, is_fresh=is_fresh))

        details_table.add_row(*row)

    return details_table


def _display_json_result(result: OperationResult) -> None:
    """Display result as JSON."""
    console.print_json(json.dumps(result.to_dict(), indent=2))
