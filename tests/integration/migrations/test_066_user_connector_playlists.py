"""Migration 066 against a database that already holds links and assignments."""

from datetime import UTC, datetime
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "065_track_fk_restrict"
_HEAD = "066_user_connector_playlists"
_FIRST = "062_mb_url_rel_match_method"

pytestmark = pytest.mark.slow


_NOW = datetime(2026, 12, 22, tzinfo=UTC)


def _insert(conn: sa.Connection, table_name: str, **values: object) -> uuid.UUID:
    row_id = uuid.uuid7()
    table = sa.Table(table_name, sa.MetaData(), autoload_with=conn)
    conn.execute(
        table.insert().values(id=row_id, created_at=_NOW, updated_at=_NOW, **values)
    )
    return row_id


def _cached_playlist(conn: sa.Connection, identifier: str) -> uuid.UUID:
    return _insert(
        conn,
        "connector_playlists",
        connector_name="spotify",
        connector_playlist_identifier=identifier,
        name=identifier,
        is_public=False,
        collaborative=False,
        items=[],
        raw_metadata={},
        last_updated=_NOW,
    )


def _link(conn: sa.Connection, user_id: str, playlist: uuid.UUID) -> None:
    canonical = _insert(
        conn, "playlists", user_id=user_id, name="Canonical", track_count=0
    )
    _insert(
        conn,
        "playlist_mappings",
        user_id=user_id,
        playlist_id=canonical,
        connector_name="spotify",
        connector_playlist_id=playlist,
        last_synced=_NOW,
    )


def _assign(conn: sa.Connection, user_id: str, playlist: uuid.UUID, tag: str) -> None:
    _insert(
        conn,
        "playlist_assignments",
        user_id=user_id,
        connector_playlist_id=playlist,
        action_type="add_tag",
        action_value=tag,
    )


def test_066_starts_empty_and_makes_an_assignment_unique_per_user(
    migration_db: str,
) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    with engine.begin() as conn:
        playlist = _cached_playlist(conn, "shared")
        _link(conn, "alice", playlist)
        _assign(conn, "alice", playlist, "mood:chill")
    same_as_alice = pytest.raises(
        sa.exc.IntegrityError, match="uq_playlist_assignments_action"
    )
    with same_as_alice, engine.begin() as conn:
        _assign(conn, "bob", playlist, "mood:chill")

    command.upgrade(cfg, _HEAD)
    command.downgrade(cfg, _FIRST)
    command.upgrade(cfg, _HEAD)

    with engine.begin() as conn:
        # A link or an assignment does not prove that the service showed it.
        seen = conn.scalar(sa.text("SELECT count(*) FROM user_connector_playlists"))
        assert seen == 0
        _assign(conn, "bob", playlist, "mood:chill")
    with same_as_alice, engine.begin() as conn:
        _assign(conn, "alice", playlist, "mood:chill")
    engine.dispose()


def test_066_table_is_tenant_isolated(migration_db: str) -> None:
    """Enabled, forced, and with the isolation policy.

    ``ENABLE`` alone exempts the table owner.
    """
    command.upgrade(alembic_config(), _HEAD)
    engine = sa.create_engine(migration_db)

    with engine.connect() as conn:
        security = conn.execute(
            sa.text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relname = 'user_connector_playlists'"
            )
        ).one()
        policies = conn.execute(
            sa.text(
                "SELECT policyname, cmd, qual FROM pg_policies "
                "WHERE tablename = 'user_connector_playlists'"
            )
        ).all()
    engine.dispose()

    assert tuple(security) == (True, True)
    [(name, command_name, predicate)] = policies
    assert (name, command_name) == ("user_isolation", "ALL")
    assert "user_id" in predicate
    assert "app.user_id" in predicate
