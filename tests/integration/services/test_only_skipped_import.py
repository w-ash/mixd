"""An import still finds a track that the user has only ever skipped.

The library rule hides such a track from every list. A resolver that applied the
rule would mint a second track, or fail on the ISRC that the hidden one holds,
and the next real play would have nothing to bring back.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from src.application.services.play_projection_service import PlayProjectionService
from src.application.services.track_resolution import TrackResolutionService
from src.domain.entities import ConnectorTrack, ConnectorTrackPlay
from src.infrastructure.persistence.database.models import DBTrack
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_track
from tests.fixtures.tenants import TEST_USER_ID

_ISRC = "CAPA19300012"
_PLAYED = datetime(2026, 3, 9, 21, 4, 0, tzinfo=UTC)


def _payload(service: str) -> ConnectorTrack:
    return make_connector_track(
        f"{service}-odessa",
        connector_name=service,
        title="Odessa",
        artist="Caribou",
        isrc=_ISRC,
    )


async def _library(uow) -> list[str]:
    page = await uow.get_track_repository().list_tracks(user_id=TEST_USER_ID)
    return [track.title for track in page["tracks"]]


async def test_a_reimport_reuses_the_track_and_a_counted_play_brings_it_back(
    db_session,
):
    uow = get_unit_of_work(db_session)
    ingest = TrackResolutionService().ingest
    (hidden,) = await ingest(
        "spotify", [_payload("spotify")], uow, user_id=TEST_USER_ID
    )
    assert await _library(uow) == []

    # The same service again by its id, then another service by the ISRC.
    for service in ("spotify", "tidal"):
        (found,) = await ingest(service, [_payload(service)], uow, user_id=TEST_USER_ID)
        assert found.id == hidden.id
    assert await db_session.scalar(select(func.count()).select_from(DBTrack)) == 1
    assert await _library(uow) == []

    listen = ConnectorTrackPlay(
        service="spotify",
        artist_name="Caribou",
        track_name="Odessa",
        played_at=_PLAYED,
        ms_played=int(timedelta(minutes=5).total_seconds() * 1000),
        user_id=TEST_USER_ID,
        service_metadata={"track_uri": "spotify:track:spotify-odessa"},
        import_timestamp=_PLAYED,
        import_source="spotify_export",
        import_batch_id="test",
    )
    plays = uow.get_connector_play_repository()
    await plays.bulk_insert_connector_plays([listen])
    await plays.bulk_update_resolution([(listen, hidden.id)], resolved_at=_PLAYED)
    await PlayProjectionService().project_observed_days(
        uow, user_id=TEST_USER_ID, played_at=[_PLAYED]
    )

    assert await _library(uow) == ["Odessa"]
