"""The policies hold when a query forgets its ``user_id`` predicate.

``test_multi_user_isolation.py`` covers the predicates themselves.
"""

from pathlib import Path
from uuid import uuid7

import psycopg
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.persistence.database.db_connection import get_session
from src.infrastructure.persistence.database.models import DBTrack, DBTrackLike
from src.infrastructure.persistence.database.user_context import user_context
from tests.fixtures.db_seeds import seed_db_track
from tests.fixtures.tenants import as_owner

# Each one is explained in docs/architecture/database.md.
_NO_POLICY_ON_PURPOSE = {
    "chat_feedback",
    "oauth_authorization_codes",
    "oauth_refresh_tokens",
    "oauth_states",
    "pending_actions",
    "schedules",
}


async def test_a_query_without_a_predicate_sees_only_the_users_rows(
    db_session: AsyncSession,
) -> None:
    mine = await seed_db_track(db_session)
    async with as_owner(db_session):
        _ = await seed_db_track(db_session, user_id="someone-else")

    ids = (await db_session.execute(select(DBTrack.id))).scalars().all()

    assert ids == [mine.id]


async def test_a_row_for_another_user_is_refused(db_session: AsyncSession) -> None:
    track = await seed_db_track(db_session)
    db_session.add(
        DBTrackLike(track_id=track.id, service="spotify", user_id="someone-else")
    )

    with pytest.raises(ProgrammingError, match="row-level security policy"):
        await db_session.flush()


@pytest.mark.usefixtures("app_database")
async def test_the_apps_login_cannot_get_past_the_policies() -> None:
    with user_context(f"nobody-{uuid7()}"):
        async with get_session() as session:
            rows = (
                await session.execute(
                    text("""
                        SELECT c.relname,
                               row_security_active(c.oid) AS enforced,
                               pg_has_role(current_user, c.relowner, 'USAGE') AS owned
                        FROM pg_class c
                        JOIN information_schema.columns col
                          ON col.table_schema = 'public'
                         AND col.table_name = c.relname
                         AND col.column_name = 'user_id'
                        WHERE c.relkind = 'r'
                          AND c.relnamespace = 'public'::regnamespace
                    """)
                )
            ).all()

    assert not [row.relname for row in rows if row.owned]
    assert {row.relname for row in rows if not row.enforced} == _NO_POLICY_ON_PURPOSE


class TestCrossTenantReferenceReport:
    """The check to run before the app moves to its own role."""

    _SQL = (
        Path(__file__).resolve().parents[3]
        / "scripts/sql/cross-tenant-track-references.sql"
    )

    def test_counts_another_users_play_source(
        self, empty_database: None, owner_url: str
    ) -> None:
        track, play, observation = uuid7(), uuid7(), uuid7()
        with psycopg.connect(owner_url.replace("+psycopg", "")) as owner:
            owner.execute(
                "INSERT INTO tracks (id, user_id, title, artists, version, "
                "created_at, updated_at) "
                "VALUES (%s, 'a', 'Song', '{}', 1, now(), now())",
                (track,),
            )
            owner.execute(
                "INSERT INTO track_plays (id, user_id, track_id, service, played_at, "
                "created_at, updated_at) "
                "VALUES (%s, 'a', %s, 'lastfm', now(), now(), now())",
                (play, track),
            )
            owner.execute(
                "INSERT INTO connector_plays (id, user_id, connector_name, "
                "connector_track_identifier, played_at, raw_metadata, created_at, "
                "updated_at) VALUES (%s, 'b', 'lastfm', 'x', now(), '{}', now(), "
                "now())",
                (observation,),
            )
            owner.execute(
                "INSERT INTO play_sources (id, user_id, track_play_id, "
                "connector_play_id, created_at, updated_at) "
                "VALUES (%s, 'b', %s, %s, now(), now())",
                (uuid7(), play, observation),
            )
            cursor = owner.execute(self._SQL.read_text())
            while cursor.nextset():
                pass
            counts = dict(cursor.fetchall())

        assert counts["play_sources"] == 1
        assert counts["track_plays"] == 0

    def test_fails_on_a_role_that_cannot_see_every_row(self, postgres_url: str) -> None:
        with (
            psycopg.connect(postgres_url.replace("+psycopg", "")) as app,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            app.execute(self._SQL.read_text())
