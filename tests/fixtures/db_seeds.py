"""Async DB-row seeders for tests that bypass the repository layer.

Prefer ``tests.fixtures.factories`` (e.g. ``make_track``) when the test flows
through a repository; use these helpers only to plant rows at the DB layer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from src.application.runner import execute_use_case
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.database.models import (
    DBConnectorPlaylist,
    DBConnectorTrack,
    DBTrack,
    metadata,
)
from src.infrastructure.persistence.database.system_engine import get_system_session
from tests.fixtures.factories import make_track
from tests.fixtures.tenants import TEST_USER_ID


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
    test savepoint. Needs ``app_database``; pair it with ``delete_user_rows``.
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


async def delete_user_rows(user_id: str) -> None:
    """Remove every committed row that a test's user produced."""
    async with get_system_session() as session:
        for table in reversed(metadata.sorted_tables):
            if "user_id" in table.columns:
                _ = await session.execute(
                    table.delete().where(table.c.user_id == user_id)
                )
