"""Workflow node definitions mapping config keys to transform functions.

This is a lookup table, not logic. Each entry maps a workflow config key
(e.g., "filter.by_metric") to the domain transform that implements it, plus a
human-readable description for the CLI.

To add a new transform:
1. Write the function in domain/transforms/ (pure)
2. Add a TransformEntry here pointing to it
3. It auto-registers as a workflow node via nodes/catalog.py

Transforms are pure, so any diagnostic logging about their inputs — such as the
missing-enricher warning below — belongs to this node layer, not the domain.

Config defaults live in ``config_fields.py`` and are applied by the executor
before a factory runs, so the ``cfg_*`` reads here carry no defaults of their
own; an accessor's zero value is only reachable for undeclared keys.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from operator import attrgetter
from typing import NamedTuple, Protocol, TypedDict
from uuid import UUID

from src.config import get_logger
from src.domain.entities.preference import PreferenceState
from src.domain.entities.shared import JsonValue
from src.domain.entities.track import TrackList
from src.domain.transforms import (
    concatenate,
    exclude_artists,
    exclude_tracks,
    filter_by_artist_ids,
    filter_by_date_range,
    filter_by_duration,
    filter_by_explicit,
    filter_by_liked_status,
    filter_by_metric_range,
    filter_by_play_history,
    filter_by_preference,
    filter_by_release_year,
    filter_by_tag,
    filter_by_tag_namespace,
    filter_duplicates,
    has_metric_values,
    interleave,
    intersect,
    reverse_tracks,
    select_by_method,
    select_by_percentage,
    sort_by_artist_name,
    sort_by_date,
    sort_by_key_function,
    sort_by_play_history,
    sort_by_preference,
    weighted_shuffle,
)
from src.domain.transforms.core import Transform
from src.domain.transforms.metric_routing import classify_metric, route_metric_sorting

from .config_accessors import (
    cfg_bool,
    cfg_float,
    cfg_int,
    cfg_str,
    cfg_str_list,
    cfg_str_or_none,
)
from .execution_context import NodeContext

logger = get_logger(__name__)

# Transform factory: takes (context, config) and returns a TrackList→TrackList transform.
type TransformFactory = Callable[
    [NodeContext, Mapping[str, JsonValue]], Transform | TrackList
]


# Reads what a transform needs from the database, before it runs. Gives the config
# that the factory gets.
type ConfigPreparation = Callable[
    [NodeContext, Mapping[str, JsonValue]], Awaitable[Mapping[str, JsonValue]]
]


class CombinerFn(Protocol):
    """Combiner: list[TrackList] → TrackList (dual-mode, returns Transform when curried)."""

    def __call__(
        self,
        tracklists: list[TrackList],
        *,
        deduplicate: bool = ...,
        tracklist: TrackList | None = ...,
    ) -> Transform | TrackList: ...


class TransformEntry(NamedTuple):
    """Transform factory with metadata for auto-registration.

    The trailing fields declare an enricher dependency that ``catalog.py``
    forwards into the node registry, where the workflow validator reads it:
    ``requires_enricher`` names the enricher type that must run upstream,
    ``requires_metric`` the metric that enricher must be configured to emit,
    and ``metric_from_config`` the config key that names the consumed metric.

    ``prepare`` is for a transform whose config names rows that the database has
    more to say about. The transform itself stays pure.
    """

    factory: TransformFactory
    description: str
    requires_enricher: str | None = None
    requires_metric: str | None = None
    metric_from_config: str | None = None
    prepare: ConfigPreparation | None = None


class CombinerEntry(NamedTuple):
    """Combiner function with metadata for auto-registration."""

    fn: CombinerFn
    description: str


# Runtime-valid states accepted by filter.by_preference's include/exclude lists.
# Unknown strings are silently dropped so a stale workflow with e.g. "liked"
# instead of "yah" can't break execution — it just produces an empty filter.
# Validation at workflow-definition time should catch typos upstream.
_VALID_PREFERENCE_STATES: frozenset[PreferenceState] = frozenset({
    "hmm",
    "nah",
    "yah",
    "star",
})


def _coerce_preference_states(values: Sequence[str]) -> list[PreferenceState]:
    """Narrow a raw str list into the PreferenceState Literal, dropping unknowns."""
    return [v for v in values if v in _VALID_PREFERENCE_STATES]


class _PlayHistoryKwargs(TypedDict):
    """Play-count and date-window constraints shared by the play-history filters."""

    min_plays: int | None
    max_plays: int | None
    start_date: str | None
    end_date: str | None
    not_played_in_days: int | None
    played_within_days: int | None
    include_missing: bool


def _play_history_kwargs(cfg: Mapping[str, JsonValue]) -> _PlayHistoryKwargs:
    """Read the constraints both play-history filters accept from node config."""
    return {
        "min_plays": cfg_int(cfg, "min_plays"),
        "max_plays": cfg_int(cfg, "max_plays"),
        "start_date": cfg_str_or_none(cfg, "start_date"),
        "end_date": cfg_str_or_none(cfg, "end_date"),
        "not_played_in_days": cfg_int(cfg, "not_played_in_days"),
        "played_within_days": cfg_int(cfg, "played_within_days"),
        "include_missing": cfg_bool(cfg, "include_missing"),
    }


def _tf(
    factory: TransformFactory,
    description: str,
    *,
    requires_enricher: str | None = None,
    requires_metric: str | None = None,
    metric_from_config: str | None = None,
    prepare: ConfigPreparation | None = None,
) -> TransformEntry:
    """Typed TransformEntry constructor enabling lambda type inference.

    basedpyright can't infer lambda parameter types from NamedTuple field context,
    but CAN infer them from an explicit Callable parameter type via bidirectional
    type inference. This gives every lambda in the registry typed `ctx` and `cfg`.
    The keyword-only fields pass straight through to the entry.
    """
    return TransformEntry(
        factory,
        description,
        requires_enricher=requires_enricher,
        requires_metric=requires_metric,
        metric_from_config=metric_from_config,
        prepare=prepare,
    )


def _warn_when_missing(
    transform: Transform | TrackList,
    *,
    missing: Callable[[TrackList], bool],
    message: str,
) -> Transform | TrackList:
    """Wrap a transform so an unenriched input warns once per execution.

    The transforms degrade gracefully on missing enrichment, which hides a
    misconfigured pipeline. This wrapper reports it when the node runs on a
    non-empty tracklist that ``missing`` says lacks the enrichment.
    """
    if isinstance(transform, TrackList):
        return transform

    def warn_then_apply(tracklist: TrackList) -> TrackList:
        if tracklist.tracks and missing(tracklist):
            logger.warning(message)
        return transform(tracklist)

    return warn_then_apply


def _warn_when_metric_missing(
    operation: str, metric_name: str, transform: Transform | TrackList
) -> Transform | TrackList:
    """Warn when a metric transform runs on a tracklist nobody enriched with it."""
    return _warn_when_missing(
        transform,
        missing=lambda tracklist: not has_metric_values(tracklist, metric_name),
        message=(
            f"{operation} '{metric_name}' has no metric data — "
            "ensure an upstream enricher for this metric is configured"
        ),
    )


def _artist_ids_from_config(cfg: Mapping[str, JsonValue]) -> frozenset[UUID]:
    """Parse ``artist_ids`` (comma-separated UUID strings) into a UUID set.

    Malformed entries are dropped rather than raising — a stale or hand-edited
    workflow with a typo'd id shouldn't break execution, matching
    ``_coerce_preference_states``'s tolerance for unknown values.
    """
    ids: set[UUID] = set()
    for raw in cfg_str_list(cfg, "artist_ids"):
        try:
            ids.add(UUID(raw))
        except ValueError:
            continue
    return frozenset(ids)


async def _with_grouped_artists(
    ctx: NodeContext, cfg: Mapping[str, JsonValue]
) -> Mapping[str, JsonValue]:
    """Add the artists that are shown as one with those of ``artist_ids``.

    The workflow stores the ids that the user picked, and a credit names one
    artist. The user can join artists, or part them, between two runs.
    """
    picked = _artist_ids_from_config(cfg)
    if not picked:
        return cfg
    workflow = ctx.extract_workflow_context()
    groups = await workflow.execute_service(
        lambda uow: uow.get_artist_group_repository().get_groups(
            picked, user_id=workflow.user_id
        )
    )
    grouped = picked.union(*(group.ids for group in groups.values()))
    return {**cfg, "artist_ids": [str(artist_id) for artist_id in sorted(grouped)]}


def _favorites_missing(favorites_only: bool) -> Callable[[TrackList], bool]:
    """Whether a ``favorites_only`` filter is about to run without its enrichment.

    ``filter_by_artist_ids`` treats missing ``favorite_artist_ids`` metadata as
    an empty set — silent by design in the domain — so the node reports the
    likely-misconfigured pipeline (no ``enricher.artist_favorites`` upstream).
    """
    return lambda tracklist: (
        favorites_only and "favorite_artist_ids" not in tracklist.metadata
    )


def _sort_by_metric(cfg: Mapping[str, JsonValue]) -> Transform | TrackList:
    """Route a metric sort, warning when an external metric was never enriched."""
    metric_name = cfg_str(cfg, "metric_name")
    transform = route_metric_sorting(metric_name, reverse=cfg_bool(cfg, "reverse"))
    if classify_metric(metric_name) != "external_metric":
        return transform
    return _warn_when_metric_missing("Sort by", metric_name, transform)


# === TRANSFORM STRATEGIES ===

TRANSFORM_REGISTRY: dict[str, dict[str, TransformEntry]] = {
    "filter": {
        "deduplicate": _tf(
            lambda _ctx, _cfg: filter_duplicates(),
            "Removes duplicate tracks",
        ),
        "by_release_date": _tf(
            lambda _ctx, cfg: filter_by_date_range(
                cfg_int(cfg, "min_age_days"),
                cfg_int(cfg, "max_age_days"),
            ),
            "Filters tracks by release date range",
        ),
        "by_release_year": _tf(
            lambda _ctx, cfg: filter_by_release_year(
                min_year=cfg_int(cfg, "min_year"),
                max_year=cfg_int(cfg, "max_year"),
                include_missing=cfg_bool(cfg, "include_missing"),
            ),
            "Filters tracks by release year range (temporally stable, e.g. 2010 to 2019)",
        ),
        "by_tracks": _tf(
            lambda ctx, cfg: exclude_tracks(
                ctx.collect_tracklists([cfg_str(cfg, "exclusion_source")])[0].tracks,
            ),
            "Excludes tracks from input that are present in exclusion source",
        ),
        "by_artists": _tf(
            lambda ctx, cfg: exclude_artists(
                ctx.collect_tracklists([cfg_str(cfg, "exclusion_source")])[0].tracks,
                cfg_bool(cfg, "exclude_all_artists"),
            ),
            "Excludes tracks whose artists appear in exclusion source",
        ),
        "by_artist_ids": _tf(
            lambda _ctx, cfg: _warn_when_missing(
                filter_by_artist_ids(
                    _artist_ids_from_config(cfg),
                    exclude=cfg_bool(cfg, "exclude"),
                    favorites_only=cfg_bool(cfg, "favorites_only"),
                ),
                missing=_favorites_missing(cfg_bool(cfg, "favorites_only")),
                message=(
                    "Filter by artist ids (favorites_only) has no favorite_artist_ids "
                    "metadata — ensure enricher.artist_favorites runs upstream"
                ),
            ),
            "Keeps (or, with exclude, drops) tracks credited to the given artist "
            "ids, optionally widened to the listener's favorited artists",
            prepare=_with_grouped_artists,
        ),
        "by_metric": _tf(
            lambda _ctx, cfg: _warn_when_metric_missing(
                "Filter by",
                cfg_str(cfg, "metric_name"),
                filter_by_metric_range(
                    metric_name=cfg_str(cfg, "metric_name"),
                    min_value=cfg_float(cfg, "min_value"),
                    max_value=cfg_float(cfg, "max_value"),
                    include_missing=cfg_bool(cfg, "include_missing"),
                ),
            ),
            "Filters tracks based on metric value range",
            metric_from_config="metric_name",
        ),
        "by_duration": _tf(
            lambda _ctx, cfg: filter_by_duration(
                min_ms=cfg_int(cfg, "min_ms"),
                max_ms=cfg_int(cfg, "max_ms"),
                include_missing=cfg_bool(cfg, "include_missing"),
            ),
            "Filters tracks by duration range (milliseconds)",
        ),
        "by_liked_status": _tf(
            lambda _ctx, cfg: filter_by_liked_status(
                service=cfg_str(cfg, "service"),
                is_liked=cfg_bool(cfg, "is_liked"),
            ),
            "Filters tracks by liked status on a specific service",
        ),
        "by_explicit": _tf(
            lambda _ctx, cfg: filter_by_explicit(
                keep=cfg_str(cfg, "keep"),
            ),
            "Filters tracks by explicit content flag",
        ),
        "by_play_history": _tf(
            lambda _ctx, cfg: filter_by_play_history(**_play_history_kwargs(cfg)),
            "Filters tracks by play count and/or listening date with flexible constraints",
        ),
        "by_first_played_date": _tf(
            lambda _ctx, cfg: filter_by_play_history(
                date_source="first_played", **_play_history_kwargs(cfg)
            ),
            "Filters tracks by when they were first played (and/or play count)",
            requires_enricher="enricher.play_history",
            requires_metric="first_played_dates",
        ),
        "by_preference": _tf(
            lambda _ctx, cfg: filter_by_preference(
                include=_coerce_preference_states(cfg_str_list(cfg, "include")) or None,
                exclude=_coerce_preference_states(cfg_str_list(cfg, "exclude")) or None,
            ),
            "Keeps (include=) or drops (exclude=) tracks by preference state",
            requires_enricher="enricher.preferences",
        ),
        "by_tag": _tf(
            lambda _ctx, cfg: filter_by_tag(
                tags=cfg_str_list(cfg, "tags"),
                match_mode="all" if cfg_str(cfg, "match_mode") == "all" else "any",
            ),
            "Keeps tracks carrying any or all of the specified tags",
            requires_enricher="enricher.tags",
        ),
        "by_tag_namespace": _tf(
            lambda _ctx, cfg: filter_by_tag_namespace(
                namespace=cfg_str(cfg, "namespace"),
                values=cfg_str_list(cfg, "values") or None,
            ),
            "Keeps tracks with a tag in the specified namespace (optionally restricted to values)",
            requires_enricher="enricher.tags",
        ),
    },
    "sorter": {
        "by_metric": _tf(
            lambda _ctx, cfg: _sort_by_metric(cfg),
            "Sorts tracks by any metric specified in config",
            metric_from_config="metric_name",
        ),
        "by_release_date": _tf(
            lambda _ctx, cfg: sort_by_key_function(
                key_fn=attrgetter("release_date"),
                metric_name="release_date",
                reverse=cfg_bool(cfg, "reverse"),
            ),
            "Sorts tracks by release date",
        ),
        "by_play_history": _tf(
            lambda _ctx, cfg: sort_by_play_history(
                start_date=cfg_str_or_none(cfg, "start_date"),
                end_date=cfg_str_or_none(cfg, "end_date"),
                not_played_in_days=cfg_int(cfg, "not_played_in_days"),
                played_within_days=cfg_int(cfg, "played_within_days"),
                reverse=cfg_bool(cfg, "reverse"),
            ),
            "Sorts tracks by play frequency within optional time windows",
        ),
        "by_preference": _tf(
            lambda _ctx, cfg: sort_by_preference(
                reverse=cfg_bool(cfg, "reverse"),
            ),
            "Sorts tracks by preference strength (star > yah > hmm > nah > unrated)",
            requires_enricher="enricher.preferences",
        ),
        "by_added_at": _tf(
            lambda _ctx, cfg: sort_by_date(
                date_source="added_at",
                ascending=cfg_bool(cfg, "ascending"),
            ),
            "Sorts tracks by date added to source playlist",
        ),
        "by_first_played": _tf(
            lambda _ctx, cfg: sort_by_date(
                date_source="first_played",
                ascending=cfg_bool(cfg, "ascending"),
            ),
            "Sorts tracks by date first played",
        ),
        "by_last_played": _tf(
            lambda _ctx, cfg: sort_by_date(
                date_source="last_played",
                ascending=cfg_bool(cfg, "ascending"),
            ),
            "Sorts tracks by date most recently played",
        ),
        "reverse": _tf(
            lambda _ctx, _cfg: reverse_tracks(),
            "Reverses current track order",
        ),
        "weighted_shuffle": _tf(
            lambda _ctx, cfg: weighted_shuffle(
                cfg_float(cfg, "shuffle_strength", 0.0),
            ),
            "Shuffles tracks with configurable strength (0.0=original order, 1.0=fully random)",
        ),
        "by_artist_name": _tf(
            lambda _ctx, cfg: sort_by_artist_name(
                reverse=cfg_bool(cfg, "reverse"),
            ),
            "Sorts tracks alphabetically by primary artist name",
        ),
    },
    "selector": {
        "limit_tracks": _tf(
            lambda _ctx, cfg: select_by_method(
                cfg_int(cfg, "count", 0),
                cfg_str(cfg, "method"),
            ),
            "Limits playlist to specified number of tracks",
        ),
        "percentage": _tf(
            lambda _ctx, cfg: select_by_percentage(
                percentage=cfg_float(cfg, "percentage", 0.0),
                method=cfg_str(cfg, "method"),
            ),
            "Selects a percentage of tracks",
        ),
    },
}

# Combiner registry: list[TrackList] → TrackList semantics.
# Upstream tracklists are collected by make_combiner_node(), not by the lambda.
COMBINER_REGISTRY: dict[str, CombinerEntry] = {
    "merge_playlists": CombinerEntry(
        concatenate,
        "Combines multiple playlists into one",
    ),
    "concatenate_playlists": CombinerEntry(  # Alias — used by 3 JSON definitions
        concatenate,
        "Joins playlists in specified order",
    ),
    "interleave_playlists": CombinerEntry(
        interleave,
        "Interleaves tracks from multiple playlists",
    ),
    "intersect_playlists": CombinerEntry(
        intersect,
        "Keeps only tracks common to all input sources",
    ),
}
