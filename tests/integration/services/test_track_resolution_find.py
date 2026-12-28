"""``find`` names the track that ``ingest`` would give, and stores nothing."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.services.track_resolution import TrackResolutionService
from src.infrastructure.persistence.database.models import metadata
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_track, make_track
from tests.fixtures.tenants import TEST_USER_ID

_ISRC = "GBAYE9200070"


@pytest.mark.parametrize(
    ("owner", "is_the_song"),
    [
        ({"isrc": _ISRC, "duration_ms": 238_000}, True),
        ({"isrc": None, "duration_ms": 238_000}, True),
        ({"isrc": _ISRC, "duration_ms": 420_000}, False),
        ({"isrc": None, "duration_ms": 420_000}, False),
        ({"title": "Lucky", "isrc": None, "duration_ms": 238_000}, False),
    ],
    ids=["same ISRC", "same names", "suspect ISRC", "another length", "another song"],
)
async def test_find_and_ingest_agree(
    db_session: AsyncSession, owner: dict[str, object], is_the_song: bool
):
    uow = get_unit_of_work(db_session)
    in_library = await uow.get_track_repository().save_track(
        make_track(
            **{"title": "Creep", "artist": "Radiohead"} | owner,
            connector_track_identifiers={},
        )
    )
    song = make_connector_track(
        "song-1",
        title="Creep",
        artist="Radiohead",
        duration_ms=238_000,
        isrc=_ISRC,
    )
    service = TrackResolutionService()

    found = await service.find("spotify", [song], uow, user_id=TEST_USER_ID)
    for table in ("connector_tracks", "track_mappings", "match_reviews"):
        count = select(func.count()).select_from(metadata.tables[table])
        assert (await db_session.execute(count)).scalar_one() == 0
    [ingested] = await service.ingest("spotify", [song], uow, user_id=TEST_USER_ID)

    assert {key: track.id for key, track in found.items()} == (
        {"song-1": in_library.id} if is_the_song else {}
    )
    assert (ingested.id == in_library.id) is is_the_song
    # Mapped now, so its id alone is enough.
    again = await service.find("spotify", [song], uow, user_id=TEST_USER_ID)
    assert again["song-1"].id == ingested.id
