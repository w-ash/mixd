"""The bulk writes hold at the largest batch a caller sends.

PostgreSQL allows 65,535 parameters in a statement, so one parameter per value
fails at a few thousand rows. A workflow writes up to 50,000 tracks, and a
service playlist has up to 10,000.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.services.track_resolution import TrackResolutionService
from src.domain.entities import PlaySource, TrackPlay
from src.domain.entities.playlist import Playlist, PlaylistEntry
from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
)
from src.domain.entities.track import TrackMetric
from src.domain.repositories.connector import ConnectorMappingSpec
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.database.models import (
    DBAlbumArtist,
    DBPlaylistTrack,
    DBTrackArtist,
    DBTrackMapping,
)
from tests.fixtures import (
    make_connector_play,
    make_connector_track,
    make_track,
    make_track_tag,
)
from tests.fixtures.db_seeds import seed_db_connector_playlist, seed_many_tracks
from tests.fixtures.tenants import TEST_USER_ID, acting_as, as_owner

_WORKFLOW_TRACKS = 50_000
_PLAYLIST_TRACKS = 10_000
_DAY_PLAYS = 20_000
_NOW = datetime(2026, 1, 1, tzinfo=UTC)

pytestmark = pytest.mark.slow


async def test_playlist_of_new_tracks(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
) -> None:
    """Every track, artist, album, mapping and playlist position is stored, and
    a changed match replaces every mapping."""
    uow = real_unit_of_work

    # Production's limit. The tables have no statistics, as in a new library.
    await db_session.execute(text("SET LOCAL statement_timeout = '30s'"))
    tracks = await TrackResolutionService().ingest(
        "spotify",
        [
            make_connector_track(
                f"new{n}",
                artist=f"Artist {n}",
                connector_artist_identifier=f"artist{n}",
                album=f"Album {n}",
                album_identifier=f"album{n}",
            )
            for n in range(_PLAYLIST_TRACKS)
        ],
        uow,
        user_id=TEST_USER_ID,
    )
    await uow.get_playlist_repository().save_playlist(
        Playlist(
            name="Everything",
            user_id=TEST_USER_ID,
            entries=[PlaylistEntry(track=track, added_at=_NOW) for track in tracks],
        )
    )

    async def count(*where: object) -> int | None:
        return await db_session.scalar(select(func.count()).where(*where))

    assert await count(DBPlaylistTrack.track_id.is_not(None)) == 10_000
    assert await count(DBTrackArtist.artist_id.is_not(None)) == 10_000
    assert await count(DBAlbumArtist.artist_id.is_not(None)) == 10_000
    assert await count(DBTrackMapping.is_primary) == 10_000

    await uow.get_connector_repository().map_tracks_to_connectors([
        ConnectorMappingSpec(track, "spotify", f"new{n}", "artist_title", 71)
        for n, track in enumerate(tracks)
    ])

    replaced = [DBTrackMapping.is_primary, DBTrackMapping.confidence == 71]
    assert await count(*replaced) == 10_000


async def test_album_credits_of_a_new_user(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
) -> None:
    """The planner has seen only another user's rows, so it expects one row."""

    async def ingest(count: int, user_id: str) -> None:
        await TrackResolutionService().ingest(
            "spotify",
            [
                make_connector_track(
                    f"{user_id}{n}",
                    artist=f"Artist {n}",
                    connector_artist_identifier=f"artist{n}",
                    album=f"Album {n}",
                    album_identifier=f"album{n}",
                )
                for n in range(count)
            ],
            real_unit_of_work,
            user_id=user_id,
        )

    async with acting_as(db_session, "an-older-user"):
        await ingest(300, "an-older-user")
    async with as_owner(db_session):
        await db_session.execute(text("ANALYZE"))
    await ingest(4_000, TEST_USER_ID)
    unlinked = await db_session.scalars(
        update(DBAlbumArtist).values(artist_id=None).returning(DBAlbumArtist.album_id)
    )

    # The joins take a tenth of this, and nested loops several times as long.
    await db_session.execute(text("SET LOCAL statement_timeout = '1s'"))
    linked = await real_unit_of_work.get_album_repository().link_credit_artists(
        list(unlinked), user_id=TEST_USER_ID
    )

    assert linked == 4_000


async def test_likes(
    db_session: AsyncSession,
    real_unit_of_work: UnitOfWorkProtocol,
    captured_sql: list[str],
) -> None:
    ids = await seed_many_tracks(db_session, _WORKFLOW_TRACKS)
    repo = real_unit_of_work.get_like_repository()
    captured_sql.clear()

    await repo.save_track_likes_batch(
        [(tid, "spotify", _NOW) for tid in ids], user_id=TEST_USER_ID
    )
    # A batch that fails is written again row by row, which hides the failure.
    assert len(captured_sql) < 200
    assert await repo.count_liked_tracks_by_service(
        ["spotify"], user_id=TEST_USER_ID
    ) == {"spotify": 50_000}
    captured_sql.clear()
    await repo.ask_removals(
        [(tid, "spotify", _NOW, "star") for tid in ids], user_id=TEST_USER_ID
    )
    # Nobody rated these songs, so every like is one to take back.
    assert await repo.count_likes_to_take_back(
        {"spotify": ("yah", "star")}, by_id=(), user_id=TEST_USER_ID
    ) == {"spotify": 50_000}
    await repo.cancel_removals(
        [(tid, "spotify") for tid in ids],
        user_id=TEST_USER_ID,
        unless_before={"spotify": ("yah",)},
    )
    assert len(captured_sql) < 20

    removed = await repo.delete_track_likes_batch(
        [(tid, "spotify") for tid in ids], user_id=TEST_USER_ID
    )
    assert removed == 50_000


async def test_songs_that_a_service_does_not_have(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
) -> None:
    ids = await seed_many_tracks(db_session, _WORKFLOW_TRACKS)
    songs = [make_track(id=tid) for tid in ids]
    recorder = real_unit_of_work.get_resolution_recorder()
    there = {"user_id": TEST_USER_ID, "connector_name": "spotify"}

    async with real_unit_of_work.savepoint():
        kept = await real_unit_of_work.get_track_repository().hold_existing(ids)
    assert kept == set(ids)
    assert await recorder.remember_not_on_service(songs, **there) == 50_000
    assert set(await recorder.not_to_ask_for(songs, **there)) == set(ids)
    assert await recorder.forget_not_on_service(ids, **there) == 50_000


async def test_tags_removed(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
) -> None:
    ids = await seed_many_tracks(db_session, _WORKFLOW_TRACKS)
    repo = real_unit_of_work.get_tag_repository()
    await repo.add_tags(
        [make_track_tag(track_id=tid, tag="mood:chill") for tid in ids],
        user_id=TEST_USER_ID,
    )

    removed = await repo.remove_tags(
        [(tid, "mood:chill") for tid in ids], user_id=TEST_USER_ID
    )

    assert set(removed) == {(tid, "mood:chill") for tid in ids}


async def test_metrics(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
) -> None:
    ids = await seed_many_tracks(db_session, _WORKFLOW_TRACKS)
    metrics = [
        TrackMetric(
            track_id=tid,
            user_id=TEST_USER_ID,
            connector_name="spotify",
            metric_type="popularity",
            value=1.0,
            collected_at=_NOW,
        )
        for tid in ids
    ]
    repo = real_unit_of_work.get_metrics_repository()

    await repo.save_track_metrics(metrics)

    stored = await repo.get_track_metrics(
        ids,
        metric_type="popularity",
        connector="spotify",
        max_age_hours=1e6,
    )
    assert stored == dict.fromkeys(ids, 1.0)


async def test_assignment_members(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
) -> None:
    ids = await seed_many_tracks(db_session, _WORKFLOW_TRACKS)
    playlist = await seed_db_connector_playlist(db_session, is_public=True)
    repo = real_unit_of_work.get_playlist_assignment_repository()
    (assignment,) = await repo.create_assignments(
        [
            PlaylistAssignment.create(
                user_id=TEST_USER_ID,
                connector_playlist_id=playlist.id,
                action_type="add_tag",
                raw_action_value="mood:chill",
            )
        ],
        user_id=TEST_USER_ID,
    )

    handled = [
        PlaylistAssignmentMember(
            user_id=TEST_USER_ID, assignment_id=assignment.id, track_id=tid
        )
        for tid in ids
    ]
    now = datetime.now(UTC)
    await repo.record_run(
        [assignment.id], handled, at=now, playlist_name="Mix", user_id=TEST_USER_ID
    )

    handled_songs = await repo.get_handled_songs([assignment.id], user_id=TEST_USER_ID)
    assert handled_songs[assignment.id].keys() == set(ids)


async def test_plays_of_one_day(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
) -> None:
    """The projection writes a day at a time, and a day has no limit."""
    ids = await seed_many_tracks(db_session, _DAY_PLAYS)
    observed = [
        make_connector_play(
            artist_name="Artist",
            track_name=f"Track {n}",
            played_at=_NOW,
            service="spotify",
            user_id=TEST_USER_ID,
        )
        for n in range(_DAY_PLAYS)
    ]
    plays = [
        TrackPlay(track_id=tid, service="spotify", played_at=_NOW, user_id=TEST_USER_ID)
        for tid in ids
    ]
    edges = [
        PlaySource(
            user_id=TEST_USER_ID, track_play_id=play.id, connector_play_id=seen.id
        )
        for play, seen in zip(plays, observed, strict=True)
    ]
    await real_unit_of_work.get_connector_play_repository().bulk_insert_connector_plays(
        observed
    )
    repo = real_unit_of_work.get_plays_repository()

    assert await repo.bulk_insert_plays(plays) == (20_000, 0)
    assert await repo.bulk_insert_plays(plays) == (0, 20_000)
    await repo.bulk_upsert_play_sources(edges)

    stored = await repo.get_play_sources_for_connector_plays(
        [seen.id for seen in observed], user_id=TEST_USER_ID
    )
    assert {(e.connector_play_id, e.track_play_id) for e in stored} == {
        (e.connector_play_id, e.track_play_id) for e in edges
    }
