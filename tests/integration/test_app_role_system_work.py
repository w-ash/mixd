"""Work that needs more than the app's role: whole-deployment reads and the CLI.

Each test sets the database URLs that a deployment can have. ``app`` is a login
that the policies apply to; ``owner`` bypasses them.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
import uuid

from alembic.config import Config
import httpx2
import psycopg
import pytest
from sqlalchemy.engine import URL, make_url

from alembic import command
from src.config.settings import settings
from src.infrastructure.persistence.database.db_connection import reset_engine_cache
from src.interface.api.app import _reap_dead_operation_runs, create_app
from src.interface.cli.admin_commands import _truncate_all
from src.interface.cli.app import _check_user_has_data
from src.interface.cli.completions import complete_workflow_id

_REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.slow


class Deployment:
    """One migrated database, reached through the URLs a test chooses."""

    def __init__(self, owner: URL, monkeypatch: pytest.MonkeyPatch) -> None:
        self._urls = {
            "owner": owner.render_as_string(hide_password=False),
            "app": owner.set(username="app_login", password="pw").render_as_string(
                hide_password=False
            ),
        }
        self._monkeypatch = monkeypatch
        self.owner = psycopg.connect(self._urls["owner"], autocommit=True)

    def use(self, *, database_url: str, owner_url: str | None = None) -> None:
        self._monkeypatch.setenv("DATABASE_URL", self._urls[database_url])
        if owner_url is None:
            self._monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
        else:
            self._monkeypatch.setenv("MIGRATION_DATABASE_URL", self._urls[owner_url])
        reset_engine_cache()

    def add_run(self, user_id: str, *, age: timedelta) -> uuid.UUID:
        run_id = uuid.uuid7()
        self.owner.execute(
            "INSERT INTO operation_runs (id, user_id, operation_type, status, "
            "started_at, counts, issues, created_at, updated_at) "
            "VALUES (%s, %s, 'import_lastfm_history', 'running', %s, '{}', '[]', "
            "now(), now())",
            (run_id, user_id, datetime.now(UTC) - age),
        )
        return run_id

    def add_track(self, user_id: str) -> None:
        self.owner.execute(
            "INSERT INTO tracks (id, user_id, title, artists, version, created_at, "
            "updated_at) VALUES (%s, %s, 'Song', '{\"names\": [\"X\"]}', 1, now(), "
            "now())",
            (uuid.uuid7(), user_id),
        )

    def add_workflow(self, user_id: str, name: str) -> None:
        self.owner.execute(
            "INSERT INTO workflows (id, user_id, name, definition, "
            "definition_version, created_at, updated_at) "
            "VALUES (%s, %s, %s, '{}', 1, now(), now())",
            (uuid.uuid7(), user_id, name),
        )


@pytest.fixture(scope="module")
def migrated_db() -> Iterator[URL]:
    from testcontainers.community.postgres import PostgresContainer

    with (
        PostgresContainer("postgres:17-alpine") as pg,
        pytest.MonkeyPatch.context() as patch,
    ):
        url = make_url(pg.get_connection_url()).set(drivername="postgresql")
        plain = url.render_as_string(hide_password=False)
        patch.setenv("DATABASE_URL", plain)
        cfg = Config(str(_REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(_REPO_ROOT / "alembic"))
        command.upgrade(cfg, "head")
        with psycopg.connect(plain) as conn:
            conn.execute(
                "CREATE ROLE app_login LOGIN PASSWORD 'pw' IN ROLE mixd_readwrite"
            )
        yield url


@pytest.fixture
def deployment(
    migrated_db: URL, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Deployment]:
    deployment = Deployment(migrated_db, monkeypatch)
    yield deployment
    deployment.owner.execute("TRUNCATE operation_runs, tracks, workflows CASCADE")
    deployment.owner.close()
    reset_engine_cache()


async def _busy_probe() -> dict[str, object]:
    transport = httpx2.ASGITransport(app=create_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        response = await c.get("/api/v1/health?busy=true")
    assert response.status_code == 200
    return response.json()


class TestDeployBusyGate:
    @pytest.mark.parametrize(
        "urls",
        [
            pytest.param({"database_url": "owner"}, id="one-owner-url"),
            pytest.param(
                {"database_url": "app", "owner_url": "owner"}, id="app-and-owner"
            ),
        ],
    )
    async def test_counts_the_runs_of_every_user(
        self, deployment: Deployment, urls: dict[str, str]
    ) -> None:
        deployment.use(**urls)
        idle = await _busy_probe()
        deployment.add_run("alice", age=timedelta(minutes=1))
        deployment.add_run("bob", age=timedelta(minutes=1))

        busy = await _busy_probe()

        assert (idle["busy"], idle["running_operation_runs"]) == (False, 0)
        assert (busy["busy"], busy["running_operation_runs"]) == (True, 2)

    async def test_reports_busy_when_the_app_role_would_hide_the_runs(
        self, deployment: Deployment
    ) -> None:
        # The owner URL was never set. The app's role sees no rows here, which
        # would read as "idle" and let a deploy kill the import.
        deployment.use(database_url="app")
        deployment.add_run("alice", age=timedelta(minutes=1))

        body = await _busy_probe()

        assert body["busy"] is True
        assert body["busy_probe_error"] == "ProgrammingError"
        assert "running_operation_runs" not in body


async def test_the_reaper_closes_another_users_dead_run(
    deployment: Deployment,
) -> None:
    deployment.use(database_url="app", owner_url="owner")
    dead = deployment.add_run("alice", age=timedelta(hours=13))
    live = deployment.add_run("bob", age=timedelta(hours=1))

    await _reap_dead_operation_runs()

    rows = deployment.owner.execute("SELECT id, status FROM operation_runs")
    assert dict(rows.fetchall()) == {dead: "error", live: "running"}


async def test_admin_reset_empties_every_users_tables(deployment: Deployment) -> None:
    # The app's role has no TRUNCATE privilege.
    deployment.use(database_url="app", owner_url="owner")
    deployment.add_track("alice")
    deployment.add_track("bob")

    await _truncate_all()

    assert deployment.owner.execute("SELECT count(*) FROM tracks").fetchone() == (0,)


class TestSyncCliReads:
    """Shell completion and the startup check, on the app's role."""

    @pytest.fixture(autouse=True)
    def _as_alice(
        self, deployment: Deployment, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        deployment.use(database_url="app")
        monkeypatch.setattr(settings.cli, "user_id", "alice")

    def test_completion_offers_the_users_own_workflows(
        self, deployment: Deployment
    ) -> None:
        deployment.add_workflow("alice", "Alice mix")
        deployment.add_workflow("bob", "Bob mix")

        assert [name for _, name in complete_workflow_id("")] == ["Alice mix"]

    def test_the_no_data_warning_depends_on_the_users_own_tracks(
        self, deployment: Deployment, capsys: pytest.CaptureFixture[str]
    ) -> None:
        deployment.add_track("bob")
        _check_user_has_data()
        assert "No data found for user alice" in capsys.readouterr().out

        deployment.add_track("alice")
        _check_user_has_data()
        assert capsys.readouterr().out == ""
