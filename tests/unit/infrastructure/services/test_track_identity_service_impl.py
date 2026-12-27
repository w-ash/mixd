"""The identity-match write: what an accepted provider match hands to the mapping."""

from unittest.mock import AsyncMock

from src.config import create_evaluation_service
from src.domain.entities import ConnectorAlbumPlacement
from src.domain.entities.album_facts import AlbumFacts
from src.domain.matching.types import RawProviderMatch
from src.infrastructure.services.track_identity_service_impl import (
    TrackIdentityServiceImpl,
)
from tests.fixtures import make_track


async def test_an_accepted_match_carries_the_providers_album_to_the_mapping():
    track = make_track(title="Creep", artist="Radiohead", duration_ms=238_000)
    placement = ConnectorAlbumPlacement(
        album_identifier="alb1",
        title="Pablo Honey",
        artists=(),
        facts=AlbumFacts(),
        disc_number=1,
        track_number=2,
    )
    raw_match = RawProviderMatch(
        connector_id="sp1",
        match_method="artist_title",
        service_data={"title": "Creep", "artist": "Radiohead", "duration_ms": 238_000},
        album=placement,
    )
    evaluated = create_evaluation_service().evaluate_raw_matches(
        [track], {track.id: raw_match}, "spotify"
    )
    connector_repo, recorder = AsyncMock(), AsyncMock()
    connector_repo.get_primary_mapping_details.return_value = {}
    recorder.active_rejections.return_value = set()
    service = TrackIdentityServiceImpl(AsyncMock(), connector_repo, recorder)

    await service.persist_identity_mappings(evaluated.accepted, "spotify")

    (specs,) = connector_repo.map_tracks_to_connectors.await_args.args
    assert [(spec.connector_id, spec.album) for spec in specs] == [("sp1", placement)]


async def test_only_a_match_that_is_stored_counts():
    """The user gave the id of the second song to another one, so it stays there."""
    songs = [
        make_track(title=title, artist="Radiohead", duration_ms=238_000)
        for title in ("Creep", "Lucky")
    ]
    evaluated = create_evaluation_service().evaluate_raw_matches(
        songs,
        {
            song.id: RawProviderMatch(
                connector_id=f"id-{song.title}",
                match_method="isrc",
                service_data={
                    "title": song.title,
                    "artist": "Radiohead",
                    "duration_ms": 238_000,
                },
            )
            for song in songs
        },
        "spotify",
    )
    connector_repo, recorder = AsyncMock(), AsyncMock()
    connector_repo.get_primary_mapping_details.return_value = {songs[0].id: {}}
    recorder.active_rejections.return_value = set()
    service = TrackIdentityServiceImpl(AsyncMock(), connector_repo, recorder)

    stored = await service.persist_identity_mappings(evaluated.accepted, "spotify")

    assert set(evaluated.accepted) == {song.id for song in songs}
    assert set(stored) == {songs[0].id}
