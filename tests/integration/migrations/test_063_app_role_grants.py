"""Migration 063 against a real Postgres: a member of the group can run the app.

The migrating role mirrors a hosted owner: ``BYPASSRLS``, but not a superuser.
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path
import uuid

from alembic.config import Config
import psycopg
from psycopg import errors, sql
import pytest
from sqlalchemy.engine import URL, make_url
from structlog.testing import capture_logs

from alembic import command
from src.infrastructure.persistence.database.db_connection import reset_engine_cache
from src.infrastructure.persistence.database.rls_check import log_rls_enforcement

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PRE = "062_mb_url_rel_match_method"
_HEAD = "063_app_role_grants"

pytestmark = pytest.mark.slow


@pytest.fixture
def admin_url() -> Iterator[URL]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:17-alpine") as pg:
        url = make_url(pg.get_connection_url()).set(drivername="postgresql")
        with _connect(url) as conn:
            conn.execute(
                "CREATE ROLE owner LOGIN PASSWORD 'pw' CREATEROLE BYPASSRLS NOSUPERUSER"
            )
            conn.execute(f'ALTER DATABASE "{url.database}" OWNER TO owner')
        yield url


def _connect(url: URL) -> psycopg.Connection:
    return psycopg.connect(url.render_as_string(hide_password=False), autocommit=True)


def _as(url: URL, role: str) -> URL:
    return url.set(username=role, password="pw")


def _alembic_config() -> Config:
    cfg = Config(str(_REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO_ROOT / "alembic"))
    return cfg


def _add_track(conn: psycopg.Connection, user_id: str) -> None:
    conn.execute(
        "INSERT INTO tracks (id, user_id, title, artists, version, created_at, "
        "updated_at) VALUES (%s, %s, 'Song', '{\"names\": [\"X\"]}', 1, now(), now())",
        (uuid.uuid7(), user_id),
    )


@pytest.mark.parametrize("owner_can_create_roles", [True, False])
def test_a_member_of_the_group_runs_the_app_under_the_policies(
    admin_url: URL, monkeypatch: pytest.MonkeyPatch, owner_can_create_roles: bool
) -> None:
    owner_url, app_url = _as(admin_url, "owner"), _as(admin_url, "app_login")
    if not owner_can_create_roles:
        with _connect(admin_url) as admin:
            admin.execute("ALTER ROLE owner NOCREATEROLE")
            admin.execute("CREATE ROLE mixd_readwrite NOLOGIN")
    # The app's own URL cannot migrate, so this also proves that Alembic uses
    # the owner's.
    monkeypatch.setenv("DATABASE_URL", app_url.render_as_string(hide_password=False))
    monkeypatch.setenv(
        "MIGRATION_DATABASE_URL", owner_url.render_as_string(hide_password=False)
    )
    cfg = _alembic_config()

    command.upgrade(cfg, _HEAD)

    with _connect(owner_url) as owner:
        owner.execute("CREATE TABLE made_later (id int)")
        _add_track(owner, "user-a")
        _add_track(owner, "user-b")
    with _connect(owner_url if owner_can_create_roles else admin_url) as conn:
        conn.execute("CREATE ROLE app_login LOGIN PASSWORD 'pw'")
        conn.execute("GRANT mixd_readwrite TO app_login")

    with _connect(app_url) as app:
        app.execute("SELECT set_config('app.user_id', 'user-a', false)")
        assert app.execute("SELECT user_id FROM tracks").fetchall() == [("user-a",)]
        app.execute("INSERT INTO made_later VALUES (1)")
        with pytest.raises(errors.InsufficientPrivilege, match="row-level security"):
            _add_track(app, "user-b")
        with pytest.raises(errors.InsufficientPrivilege, match="alembic_version"):
            app.execute("UPDATE alembic_version SET version_num = version_num")

    command.downgrade(cfg, _PRE)

    with _connect(owner_url) as owner:
        owner.execute("CREATE TABLE made_after_downgrade (id int)")
    with _connect(app_url) as app:
        for table in ("tracks", "made_later", "made_after_downgrade"):
            with pytest.raises(errors.InsufficientPrivilege):
                app.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table)))

    command.upgrade(cfg, _HEAD)

    with _connect(app_url) as app:
        app.execute("SELECT set_config('app.user_id', 'user-b', false)")
        assert app.execute("SELECT user_id FROM tracks").fetchall() == [("user-b",)]


def test_alembic_refuses_a_role_that_does_not_own_the_schema(
    admin_url: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The policies hide every row from it, so a data migration would do nothing
    and still record itself as done."""
    owner_url, app_url = _as(admin_url, "owner"), _as(admin_url, "app_login")
    cfg = _alembic_config()
    monkeypatch.setenv("DATABASE_URL", owner_url.render_as_string(hide_password=False))
    command.upgrade(cfg, _HEAD)
    with _connect(owner_url) as owner:
        owner.execute("CREATE ROLE app_login LOGIN PASSWORD 'pw'")
        owner.execute("GRANT ALL ON alembic_version TO app_login")

    monkeypatch.setenv("DATABASE_URL", app_url.render_as_string(hide_password=False))
    with pytest.raises(RuntimeError, match="MIGRATION_DATABASE_URL") as raised:
        command.stamp(cfg, _PRE)

    assert "postgresql" not in str(raised.value)
    with _connect(owner_url) as owner:
        version = owner.execute("SELECT version_num FROM alembic_version").fetchone()
    assert version == ("063_app_role_grants",)


def test_startup_log_tells_a_bypassing_role_from_an_enforcing_one(
    admin_url: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_url, app_url = _as(admin_url, "owner"), _as(admin_url, "app_login")
    monkeypatch.setenv("DATABASE_URL", owner_url.render_as_string(hide_password=False))
    command.upgrade(_alembic_config(), _HEAD)
    with _connect(owner_url) as owner:
        owner.execute(
            "CREATE ROLE app_login LOGIN PASSWORD 'pw' IN ROLE mixd_readwrite"
        )

    logged: dict[str, tuple[str, str]] = {}
    for url in (owner_url, app_url):
        monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
        reset_engine_cache()
        with capture_logs() as logs:
            asyncio.run(log_rls_enforcement())
        reset_engine_cache()
        [entry] = [e for e in logs if "db_role" in e]
        logged[entry["db_role"]] = (entry["log_level"], entry["event"])

    assert logged == {
        "owner": (
            "warning",
            "Row-level security is NOT enforcing: the database role bypasses it",
        ),
        "app_login": ("info", "Row-level security is enforcing"),
    }
