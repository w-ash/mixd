"""Async DB-row seeders for tests that bypass the repository layer.

Prefer ``tests.fixtures.factories`` (e.g. ``make_track``) when the test flows
through a repository; use these helpers only to plant rows at the DB layer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.runner import execute_use_case
from src.domain.entities.playlist_assignment import (
    AssignmentActionType,
    PlaylistAssignment,
)
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBConnectorPlaylist,
    DBConnectorTrack,
    DBTrack,
)
from tests.fixtures.factories import make_track
from tests.fixtures.tenants import TEST_USER_ID, as_owner


def _uid() -> str:
    return uuid4().hex[:8]


async def seed_db_track(
    session: AsyncSession,
    *,
    title: str | None = None,
    artist: str = "Test Artist",
    user_id: str = TEST_USER_ID,
    **overrides,
) -> DBTrack:
    uid = _uid()
    kwargs: dict[str, object] = {
        "title": title or f"Track {uid}",
        "artists": {"names": [artist]},
        "user_id": user_id,
    }
    kwargs.update(overrides)
    track = DBTrack(**kwargs)
    session.add(track)
    await session.flush()
    return track


async def seed_many_tracks(session: AsyncSession, count: int) -> list[UUID]:
    """Insert ``count`` tracks in one statement, for a test of a large batch."""
    ids = await session.scalars(
        text(
            """
            INSERT INTO tracks
                (id, user_id, title, artists, version, created_at, updated_at)
            SELECT gen_random_uuid(), :user_id, 'Track ' || n,
                '{"names": ["Artist"]}', 1, now(), now()
            FROM generate_series(1, :count) AS n
            RETURNING id
            """
        ),
        {"user_id": TEST_USER_ID, "count": count},
    )
    # Without statistics the planner scans the table for each foreign key check.
    async with as_owner(session):
        await session.execute(text("ANALYZE tracks"))
    return list(ids)


async def seed_db_connector_track(
    session: AsyncSession,
    *,
    connector_name: str = "spotify",
    artist: str = "Test Artist",
    **overrides,
) -> DBConnectorTrack:
    uid = _uid()
    kwargs: dict[str, object] = {
        "connector_name": connector_name,
        "connector_track_identifier": f"{connector_name}_ct_{uid}",
        "title": f"CT {uid}",
        "artists": {"names": [artist]},
        "raw_metadata": {},
        "last_updated": datetime.now(UTC),
    }
    kwargs.update(overrides)
    ct = DBConnectorTrack(**kwargs)
    session.add(ct)
    await session.flush()
    return ct


async def seed_db_connector_playlist(
    session: AsyncSession,
    *,
    connector_name: str = "spotify",
    **overrides,
) -> DBConnectorPlaylist:
    uid = _uid()
    kwargs: dict[str, object] = {
        "connector_name": connector_name,
        "connector_playlist_identifier": f"{connector_name}_pl_{uid}",
        "name": f"Playlist {uid}",
        "raw_metadata": {},
        "last_updated": datetime.now(UTC),
    }
    kwargs.update(overrides)
    pl = DBConnectorPlaylist(**kwargs)
    session.add(pl)
    await session.flush()
    return pl


async def commit_mapped_track(
    user_id: str, connector: str, external_id: str, *, duration_ms: int
) -> None:
    """Commit a canonical track that is already mapped to a service's id.

    For code that opens its own sessions, which never see rows pending inside a
    test savepoint. Pair it with the ``empty_database`` fixture.
    ``duration_ms`` must match the service's: the play resolver skips a play
    whose duration it cannot verify.
    """
    track = make_track(
        title="Achilles Last Stand",
        artist="Led Zeppelin",
        user_id=user_id,
        duration_ms=duration_ms,
        connector_track_identifiers={},
    )

    async def _save(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            saved = await uow.get_track_repository().save_track(track)
            _ = await uow.get_connector_repository().map_track_to_connector(
                saved, connector, external_id, "direct_import", 100
            )
            await uow.commit()

    await execute_use_case(_save, user_id=user_id)


async def commit_playlist_rule(
    user_id: str,
    connector_playlist_id: UUID,
    action_type: AssignmentActionType,
    value: str,
    *,
    only_later: bool = False,
) -> UUID:
    """Commit a rule on a cached playlist, and give its id."""
    rule = PlaylistAssignment.create(
        user_id=user_id,
        connector_playlist_id=connector_playlist_id,
        action_type=action_type,
        raw_action_value=value,
        only_songs_added_later=only_later,
    )

    async def _save(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            _ = await uow.get_playlist_assignment_repository().create_assignments(
                [rule], user_id=user_id
            )
            await uow.commit()

    await execute_use_case(_save, user_id=user_id)
    return rule.id


async def read_album_placements(
    session: AsyncSession, user_id: str = TEST_USER_ID
) -> dict[str, str | None]:
    """The title of each of the user's tracks, and of the album it is on."""
    rows = await session.execute(
        select(DBTrack.title, DBAlbum.title)
        .outerjoin(DBAlbum, DBAlbum.id == DBTrack.album_id)
        .where(DBTrack.user_id == user_id)
    )
    return dict(rows.all())
