"""Register workflow nodes for music data processing pipeline.

This module defines all available nodes that process track collections through
import, enrichment, filtering, sorting, and export stages. Each node handles
specific music data operations like fetching playlists from Spotify, adding
Last.fm play counts, filtering by release date, or creating new playlists.

Source and destination nodes are registered explicitly (each has unique factory
logic). A service has the enricher nodes that its capabilities ask for. Transform and combiner nodes are auto-registered from
their registries — adding a new filter/sorter/selector/combiner only requires
touching transform_definitions.py.
"""

from src.application.use_cases._shared.connector_catalog import descriptors_with
from src.application.use_cases._shared.metric_config import default_metric_config

from .config_fields import enricher_node_id, liked_status_node_id
from .destination import create_playlist, update_playlist
from .enricher import make_liked_status_enricher
from .factories import (
    build_external_enrichment_config,
    build_play_history_enrichment_config,
    create_enricher_node,
    make_combiner_node,
    make_node,
    static_enrichment_config,
)
from .registry import node
from .source import (
    playlist_source,
    source_liked_tracks,
    source_played_tracks,
    source_preferred_tracks,
)
from .transform_definitions import COMBINER_REGISTRY, TRANSFORM_REGISTRY

# === SOURCE NODES ===
_ = node(
    "source.playlist",
    description="Fetches a playlist from any connector or canonical source with smart ID resolution",
    output_type="tracklist",
)(playlist_source)

_ = node(
    "source.liked_tracks",
    description="Retrieves liked tracks from canonical database for composition with filters/sorters",
    output_type="tracklist",
)(source_liked_tracks)

_ = node(
    "source.played_tracks",
    description="Retrieves tracks from play history for composition with filters/sorters",
    output_type="tracklist",
)(source_played_tracks)

_ = node(
    "source.preferred_tracks",
    description="Retrieves tracks by preference state (hmm/nah/yah/star)",
    output_type="tracklist",
)(source_preferred_tracks)

# === ENRICHER NODES ===
for _service in descriptors_with("track_enrichment"):
    _metrics = default_metric_config()
    _labels = [
        _metrics.get_metric_label(metric)
        for metric in _metrics.get_connector_metrics(_service.name)
    ]
    _ = node(
        enricher_node_id(_service),
        description=(
            f"Finds the tracks on {_service.display_name} and adds what it knows: "
            f"{', '.join(_labels)}"
        ),
        input_type="tracklist",
        output_type="tracklist",
        required_connectors=[_service.name],
    )(
        create_enricher_node(
            build_external_enrichment_config(_service.name),
            enricher_label=_service.name,
        ),
    )

_ = node(
    "enricher.play_history",
    description="Enriches tracks with play counts and listening history from internal database",
    input_type="tracklist",
    output_type="tracklist",
    emits_metrics_from_config="metrics",
    metric_config_corequisites={"period_days": "period_plays"},
)(create_enricher_node(build_play_history_enrichment_config))

_ = node(
    "enricher.preferences",
    description="Enriches tracks with user preferences (hmm/nah/yah/star) from internal database",
    input_type="tracklist",
    output_type="tracklist",
)(
    create_enricher_node(
        static_enrichment_config("preferences"), enricher_label="preferences"
    )
)

_ = node(
    "enricher.tags",
    description="Enriches tracks with user tags from internal database",
    input_type="tracklist",
    output_type="tracklist",
)(create_enricher_node(static_enrichment_config("tags"), enricher_label="tags"))

_ = node(
    "enricher.artist_favorites",
    description="Enriches the tracklist with the listener's favorited artist ids",
    input_type="tracklist",
    output_type="tracklist",
)(
    create_enricher_node(
        static_enrichment_config("artist_favorites"),
        enricher_label="artist_favorites",
    )
)

for _service in descriptors_with("likes_check"):
    _ = node(
        liked_status_node_id(_service),
        description=f"Checks which tracks the user likes on {_service.display_name}",
        input_type="tracklist",
        output_type="tracklist",
        required_connectors=[_service.name],
    )(make_liked_status_enricher(_service))

# === TRANSFORM NODES (auto-registered from TRANSFORM_REGISTRY) ===
for _category, _entries in TRANSFORM_REGISTRY.items():
    for _node_type, _entry in _entries.items():
        _ = node(
            f"{_category}.{_node_type}",
            description=_entry.description,
            input_type="tracklist",
            output_type="tracklist",
            requires_enricher=_entry.requires_enricher,
            requires_metric=_entry.requires_metric,
            metric_from_config=_entry.metric_from_config,
        )(make_node(_category, _node_type))

# === COMBINER NODES (auto-registered from COMBINER_REGISTRY) ===
for _combiner_type, _combiner_entry in COMBINER_REGISTRY.items():
    _ = node(
        f"combiner.{_combiner_type}",
        description=_combiner_entry.description,
        input_type="tracklist",
        output_type="tracklist",
    )(make_combiner_node(_combiner_type))

# === DESTINATION NODES ===
_ = node(
    "destination.create_playlist",
    description="Creates a playlist with optional connector sync",
    input_type="tracklist",
    output_type="playlist_id",
)(create_playlist)

_ = node(
    "destination.update_playlist",
    description="Updates playlists with sophisticated differential operations",
    input_type="tracklist",
    output_type="playlist_id",
)(update_playlist)
