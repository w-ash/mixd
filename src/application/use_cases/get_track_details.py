"""Use case for retrieving full track details with assembled metadata.

Gathers data from multiple repositories (tracks, likes, plays, playlists)
within a single UoW scope. The key differentiator is the `playlists` field
answering "which playlists contain this track?".
"""

from datetime import datetime
from uuid import UUID

from attrs import Factory, define, field

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases._shared.service_links import in_users_country
from src.application.use_cases._shared.track_annotations import read_track_annotations
from src.domain.entities import Playlist, Track
from src.domain.entities.preference import PreferenceState
from src.domain.repositories.connector import FullMappingInfo
from src.domain.repositories.play import PlayAggregationResult
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class GetTrackDetailsCommand:
    user_id: str
    track_id: UUID


@define(frozen=True, slots=True)
class ConnectorMappingInfo:
    """Connector mapping details for display with full provenance."""

    connector_name: str
    connector_track_id: str
    mapping_id: UUID
    match_method: str = ""
    confidence: int = 0
    origin: str = "automatic"
    is_primary: bool = False
    connector_track_title: str = ""
    connector_track_artists: list[str] = Factory(list[str])
    # The song's own page at the service. None where it has none.
    external_url: str | None = None


@define(frozen=True, slots=True)
class PlaySummary:
    """Aggregated play statistics."""

    total_plays: int
    first_played: datetime | None
    last_played: datetime | None


@define(frozen=True, slots=True)
class PlaylistSummary:
    """Lightweight playlist reference for track detail views."""

    id: UUID
    name: str
    description: str | None


@define(frozen=True, slots=True)
class TrackDetailsResult:
    """Assembled track detail view with data from multiple repositories."""

    track: Track
    connector_mappings: list[ConnectorMappingInfo]
    play_summary: PlaySummary
    playlists: list[PlaylistSummary]
    # The cover of its album. None while no service has stated one.
    cover_url: str | None = None
    # No counted play, like, playlist, preference or tag.
    outside_library: bool = False
    preference: PreferenceState | None = None
    tags: list[str] = field(factory=list)


async def _build_connector_mappings(
    full_mappings: list[FullMappingInfo], uow: UnitOfWorkProtocol, *, user_id: str
) -> list[ConnectorMappingInfo]:
    """Build connector mapping info from full repository data."""
    catalog = default_connector_catalog()
    urls: dict[tuple[str, str], str | None] = {}
    for service in sorted({m["connector_name"] for m in full_mappings}):
        found = await in_users_country(
            {
                m["connector_track_id"]: catalog.track_url(
                    service, m["connector_track_id"]
                )
                for m in full_mappings
                if m["connector_name"] == service
            },
            service,
            uow,
            user_id=user_id,
        )
        urls |= {(service, track_id): url for track_id, url in found.items()}
    return [
        ConnectorMappingInfo(
            mapping_id=m["mapping_id"],
            connector_name=m["connector_name"],
            connector_track_id=m["connector_track_id"],
            match_method=m["match_method"],
            confidence=m["confidence"],
            origin=m["origin"],
            is_primary=m["is_primary"],
            connector_track_title=m["connector_track_title"],
            connector_track_artists=m["connector_track_artists"],
            external_url=urls[m["connector_name"], m["connector_track_id"]],
        )
        for m in full_mappings
    ]


def _build_play_summary(play_agg: PlayAggregationResult, track_id: UUID) -> PlaySummary:
    """Build play summary from aggregation data."""
    return PlaySummary(
        total_plays=play_agg.get("total_plays", {}).get(track_id, 0),
        first_played=play_agg.get("first_played_dates", {}).get(track_id),
        last_played=play_agg.get("last_played_dates", {}).get(track_id),
    )


def _build_playlist_summaries(playlists: list[Playlist]) -> list[PlaylistSummary]:
    """Build lightweight playlist references."""
    return [
        PlaylistSummary(id=p.id, name=p.name, description=p.description)
        for p in playlists
    ]


@define(slots=True)
class GetTrackDetailsUseCase:
    """Assemble full track details from multiple repositories."""

    async def execute(
        self, command: GetTrackDetailsCommand, uow: UnitOfWorkProtocol
    ) -> TrackDetailsResult:
        """Fetch track with its cover, play stats, and playlist memberships.

        Args:
            command: Contains track_id to look up.
            uow: Unit of work for repository access.

        Returns:
            TrackDetailsResult with the metadata of all of them.
        """
        track_id = command.track_id
        async with uow:
            track_repo = uow.get_track_repository()
            track = await track_repo.get_track_by_id(
                track_id, user_id=command.user_id, with_credits=True
            )
            outside_library = await track_repo.find_outside_library_ids(
                [track_id], user_id=command.user_id
            )

            # Sequential: overhead of TaskGroup not justified for a few small queries
            connector_repo = uow.get_connector_repository()
            plays_repo = uow.get_plays_repository()
            playlist_repo = uow.get_playlist_repository()

            full_mappings = await connector_repo.get_full_mappings_for_track(
                track_id, user_id=command.user_id
            )
            play_agg = await plays_repo.get_play_aggregations(
                [track_id],
                ["total_plays", "last_played_dates", "first_played_dates"],
                user_id=command.user_id,
            )
            playlists = await playlist_repo.get_playlists_for_track(
                track_id, user_id=command.user_id
            )

            covers = (
                await uow.get_album_repository().get_cover_urls(
                    [track.album_id], user_id=command.user_id
                )
                if track.album_id is not None
                else {}
            )
            annotations = await read_track_annotations(
                [track_id], uow, user_id=command.user_id
            )

            return TrackDetailsResult(
                track=track,
                connector_mappings=await _build_connector_mappings(
                    full_mappings, uow, user_id=command.user_id
                ),
                play_summary=_build_play_summary(play_agg, track_id),
                playlists=_build_playlist_summaries(playlists),
                cover_url=covers.get(track.album_id) if track.album_id else None,
                outside_library=track_id in outside_library,
                preference=annotations.preferences.get(track_id),
                tags=annotations.tags.get(track_id, []),
            )
