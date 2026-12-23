"""End-to-end test for migrations 067 (album tables) and 068 (album backfill).

The integration harness migrates an empty database, so the way the two
migrations treat rows, commit, and undo is only proven by driving the chain with
a library in place. ``test_album_backfill.py`` owns what the backfill statements
do with each kind of row; here one track goes 066 → 068 → 066 → 068.

Marked ``slow``: spins a dedicated container and runs the chain to 066 first.
"""

import json
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from alembic import command
from src.infrastructure.persistence.database import backfills
from tests.fixtures.alembic_env import alembic_config

_PRE = "066_user_connector_playlists"
_TABLES = "067_album_tables"
_HEAD = "068_backfill_albums"

_ALBUM_TABLES = frozenset({
    "albums",
    "connector_albums",
    "album_mappings",
    "album_artists",
    "connector_album_artists",
})

pytestmark = pytest.mark.slow


def _seed(conn: sa.Connection) -> None:
    """One resolved artist, one track of theirs, and its Spotify payload."""
    ids = {name: uuid.uuid7() for name in ("artist", "track", "ct", "mapping")}
    conn.execute(
        sa.text(
            "INSERT INTO artists (id, user_id, name, created_at, updated_at) "
            "VALUES (:artist, 'u1', 'Nirvana', now(), now())"
        ),
        ids,
    )
    conn.execute(
        sa.text(
            "INSERT INTO tracks (id, user_id, title, artists, album, version, "
            "created_at, updated_at) VALUES (:track, 'u1', 'Lithium', "
            "'{\"names\": [\"Nirvana\"]}', 'Nevermind (Remastered)', 1, now(), now())"
        ),
        ids,
    )
    conn.execute(
        sa.text(
            "INSERT INTO track_artists (id, user_id, track_id, artist_id, position, "
            "credited_name, created_at, updated_at) "
            "VALUES (gen_random_uuid(), 'u1', :track, :artist, 0, 'Nirvana', "
            "now(), now())"
        ),
        ids,
    )
    dump = {
        "id": "sp1",
        "album": {"id": "alb1", "name": "Nevermind (Remastered)"},
    }
    conn.execute(
        sa.text(
            "INSERT INTO connector_tracks (id, connector_name, "
            "connector_track_identifier, title, artists, raw_metadata, "
            "last_updated, created_at, updated_at) "
            "VALUES (:ct, 'spotify', 'sp1', 'Lithium', '{\"names\": [\"Nirvana\"]}', "
            "CAST(:raw AS JSONB), now(), now(), now())"
        ),
        {**ids, "raw": json.dumps(dump)},
    )
    conn.execute(
        sa.text(
            "INSERT INTO track_mappings (id, user_id, track_id, connector_track_id, "
            "connector_name, match_method, confidence, origin, is_primary, "
            "created_at, updated_at) VALUES (:mapping, 'u1', :track, :ct, 'spotify', "
            "'direct_import', 100, 'automatic', TRUE, now(), now())"
        ),
        ids,
    )


def _names(engine: sa.Engine, sql: str) -> set[str]:
    with engine.connect() as conn:
        return {row[0] for row in conn.execute(sa.text(sql))}


def _tables(engine: sa.Engine) -> set[str]:
    return _names(
        engine,
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public'",
    )


def _rls_forced(engine: sa.Engine) -> set[str]:
    return _names(
        engine,
        "SELECT relname FROM pg_class WHERE relrowsecurity AND relforcerowsecurity",
    )


def _library(engine: sa.Engine) -> list[tuple]:
    """The seeded track, its album, the album's credit, and its Spotify edition."""
    with engine.connect() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                sa.text(
                    "SELECT t.title, a.title, ar.name, ca.title "
                    "FROM tracks t JOIN albums a ON a.id = t.album_id "
                    "JOIN album_artists aa ON aa.album_id = a.id "
                    "JOIN artists ar ON ar.id = aa.artist_id "
                    "JOIN album_mappings am ON am.album_id = a.id "
                    "JOIN connector_albums ca ON ca.id = am.connector_album_id "
                    "JOIN connector_tracks ct ON ct.connector_album_id = ca.id"
                )
            )
        ]


def test_the_chain_builds_drops_and_rebuilds_the_album_schema(
    migration_db: str,
) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    with engine.begin() as conn:
        _seed(conn)
    forced_before = _rls_forced(engine)
    library = [("Lithium", "Nevermind", "Nirvana", "Nevermind (Remastered)")]

    command.upgrade(cfg, _HEAD)

    assert _library(engine) == library
    # The user-scoped three join the protected set, and the connector cache
    # stays global.
    assert _rls_forced(engine) == forced_before | {
        "albums",
        "album_mappings",
        "album_artists",
    }
    assert "ix_albums_title_trgm" in _names(engine, "SELECT indexname FROM pg_indexes")

    command.downgrade(cfg, _PRE)

    assert not _ALBUM_TABLES & _tables(engine)
    assert _rls_forced(engine) == forced_before
    # The library the album tables were built from is untouched.
    assert _names(engine, "SELECT album FROM tracks") == {"Nevermind (Remastered)"}

    command.upgrade(cfg, _HEAD)

    assert _library(engine) == library
    engine.dispose()


def test_a_failed_backfill_keeps_the_tables_and_can_run_again(
    migration_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    with engine.begin() as conn:
        _seed(conn)

    with monkeypatch.context() as patch:
        patch.setattr(backfills, "backfill_albums_sql", lambda: "SELECT 1 / 0")
        with pytest.raises(sa.exc.DataError, match="division by zero"):
            command.upgrade(cfg, _HEAD)

    # 067 stands, and nothing of 068 does, its first statement included.
    assert _names(engine, "SELECT version_num FROM alembic_version") == {_TABLES}
    assert _names(engine, "SELECT title FROM connector_albums") == set()

    command.upgrade(cfg, _HEAD)

    assert _library(engine) == [
        ("Lithium", "Nevermind", "Nirvana", "Nevermind (Remastered)")
    ]
    engine.dispose()


def test_the_backfill_fails_for_an_owner_that_the_policies_filter(
    migration_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without ``BYPASSRLS`` it would see no track, and record itself as done."""
    admin = sa.create_engine(migration_db, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(
            sa.text("CREATE ROLE owner LOGIN PASSWORD 'pw' CREATEROLE BYPASSRLS")
        )
        conn.execute(
            sa.text(
                f'ALTER DATABASE "{make_url(migration_db).database}" OWNER TO owner'
            )
        )
    monkeypatch.setenv(
        "DATABASE_URL",
        make_url(migration_db)
        .set(username="owner", password="pw")
        .render_as_string(hide_password=False),
    )
    cfg = alembic_config()
    command.upgrade(cfg, _TABLES)
    with admin.connect() as conn:
        _seed(conn)
        conn.execute(sa.text("ALTER ROLE owner NOBYPASSRLS"))

    with pytest.raises(sa.exc.ProgrammingError, match="row-level security policy"):
        command.upgrade(cfg, _HEAD)

    assert _names(admin, "SELECT version_num FROM alembic_version") == {_TABLES}
    assert _names(admin, "SELECT title FROM connector_albums") == set()

    with admin.connect() as conn:
        conn.execute(sa.text("ALTER ROLE owner BYPASSRLS"))
    command.upgrade(cfg, _HEAD)

    assert _library(admin) == [
        ("Lithium", "Nevermind", "Nirvana", "Nevermind (Remastered)")
    ]
    admin.dispose()


def test_the_tables_migration_gives_up_on_a_running_import(
    migration_db: str,
) -> None:
    """While it waits, every read of ``tracks`` waits behind it."""
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    with engine.connect() as an_import:
        _seed(an_import)
        with pytest.raises(sa.exc.OperationalError, match="lock timeout"):
            command.upgrade(cfg, _TABLES)
        an_import.commit()

    assert _names(engine, "SELECT version_num FROM alembic_version") == {_PRE}
    assert not _ALBUM_TABLES & _tables(engine)

    command.upgrade(cfg, _HEAD)

    assert _library(engine) == [
        ("Lithium", "Nevermind", "Nirvana", "Nevermind (Remastered)")
    ]
    engine.dispose()
