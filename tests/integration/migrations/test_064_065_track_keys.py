"""Migrations 064 and 065 against a database that already holds rows."""

from uuid import uuid7

import psycopg
from psycopg import errors
import pytest

from alembic import command
from tests.fixtures.alembic_env import alembic_config

pytestmark = pytest.mark.slow


def _add_review(conn: psycopg.Connection, track: object, weight: float) -> None:
    connector_track = uuid7()
    conn.execute(
        "INSERT INTO connector_tracks (id, connector_name, connector_track_identifier, "
        "title, artists, raw_metadata, last_updated, created_at, updated_at) "
        "VALUES (%s, 'spotify', %s, 'Song', '{}', '{}', now(), now(), now())",
        (connector_track, str(connector_track)),
    )
    conn.execute(
        "INSERT INTO match_reviews (id, user_id, track_id, connector_name, "
        "connector_track_id, match_method, confidence, match_weight, status, "
        "created_at, updated_at) "
        "VALUES (%s, 'u', %s, 'spotify', %s, 'isrc', 60, %s, 'pending', now(), now())",
        (uuid7(), track, connector_track, weight),
    )


def test_a_downgrade_keeps_reviews_writable_and_restores_the_cascade(
    migration_db: str,
) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "065_track_fk_restrict")
    track = uuid7()
    with psycopg.connect(migration_db.replace("+psycopg", ""), autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tracks (id, user_id, title, artists, version, created_at, "
            "updated_at) VALUES (%s, 'u', 'Song', '{}', 1, now(), now())",
            (track,),
        )
        conn.execute(
            "INSERT INTO track_likes (id, user_id, track_id, service, created_at, "
            "updated_at) VALUES (%s, 'u', %s, 'spotify', now(), now())",
            (uuid7(), track),
        )
        _add_review(conn, track, 8.5)
        with pytest.raises(errors.ForeignKeyViolation):
            conn.execute("DELETE FROM tracks")

        command.downgrade(cfg, "063_app_role_grants")

        _add_review(conn, track, 9.5)
        conn.execute("UPDATE match_reviews SET status = 'accepted'")
        command.upgrade(cfg, "head")
        weights = conn.execute(
            "SELECT match_weight, status FROM match_reviews ORDER BY 1"
        ).fetchall()
        assert weights == [(8.5, "accepted"), (9.5, "accepted")]

        command.downgrade(cfg, "064_unbounded_match_weight")
        conn.execute("DELETE FROM tracks")
        assert conn.execute("SELECT count(*) FROM track_likes").fetchone() == (0,)
