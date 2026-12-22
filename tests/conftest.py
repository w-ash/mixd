"""Root test configuration with PostgreSQL via testcontainers.

Modern test fixtures providing:
- Session-scoped PostgreSQL container (one per pytest-xdist worker)
- Per-test isolation via nested transactions (savepoint rollback)
- 2026 pytest async fixture patterns (asyncio_mode=auto)
"""

from collections.abc import AsyncIterator, Iterator
import os
import sys
from unittest.mock import patch

from hypothesis import HealthCheck, settings
import psycopg
import pytest
from pytest_asyncio import fixture as async_fixture
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from alembic import command
from src.infrastructure.persistence.database.db_connection import (
    create_db_engine,
    create_session_factory,
    reset_engine_cache,
)
from tests.fixtures.alembic_env import alembic_config
from tests.fixtures.tenants import TEST_USER_ID, limit_to_app_role

# Loaded only by mutation runs (`[tool.mutmut] pytest_add_cli_args`); the
# scripts/mutmut_run.py docstring gives the reasons for each setting.
settings.register_profile(
    "mutmut",
    derandomize=True,
    database=None,
    suppress_health_check=[HealthCheck.differing_executors],
)


def pytest_configure(config: pytest.Config) -> None:
    """Configure test environment: OrbStack compatibility + production DB guard.

    Fires before any test collection or fixture runs.

    OrbStack uses a non-standard Docker socket path. When detected, we set
    DOCKER_HOST so testcontainers can find it, and TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE
    so the container-internal mount uses the standard path. This is a no-op for
    Docker Desktop and CI (where DOCKER_HOST is already set or the default works).

    The DATABASE_URL guard prevents tests from accidentally hitting a production
    database. Tests using ``db_session`` override this per-test.
    """
    from pathlib import Path

    # OrbStack testcontainers compatibility — auto-detect socket
    orbstack_sock = Path.home() / ".orbstack/run/docker.sock"
    if orbstack_sock.exists() and "DOCKER_HOST" not in os.environ:
        os.environ["DOCKER_HOST"] = f"unix://{orbstack_sock}"
        os.environ["TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE"] = "/var/run/docker.sock"

    # Guard against accidental production DB usage
    os.environ["DATABASE_URL"] = (
        "postgresql+psycopg://guard:guard@localhost:1/DO_NOT_USE"
    )
    # Alembic prefers this one, so an exported value would skip the guard above.
    _ = os.environ.pop("MIGRATION_DATABASE_URL", None)

    # Force monochrome Rich/Click output. Some CI runners enable ANSI color
    # detection where local shells don't; Typer's Rich-rendered error panels
    # then style option names character-by-character (e.g. "--at" becomes
    # two separately-styled segments with a reset code between the hyphens),
    # breaking any CliRunner test that asserts a literal substring of styled
    # text. NO_COLOR (https://no-color.org/) is honored by Rich and Click.
    os.environ["NO_COLOR"] = "1"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Auto-apply unit/integration markers based on test file location.

    Tests under tests/unit/ get @pytest.mark.unit, tests under
    tests/integration/ get @pytest.mark.integration. This replaces
    per-function decorators and makes `-m "unit"` / `-m "integration"`
    filtering reliable without any boilerplate.
    """
    for item in items:
        path = str(item.fspath)
        if "/tests/unit/" in path:
            item.add_marker(pytest.mark.unit)
        elif "/tests/integration/" in path:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(autouse=True, scope="session")
def _structlog_never_caches():
    """Keep structlog reconfigurable for the whole session.

    ``setup_logging()`` configures structlog with ``cache_logger_on_first_use``
    so production loggers bind their processor chain once. A test that calls it
    would freeze every module-level logger on that xdist worker, and every later
    ``structlog.testing.capture_logs()`` on the same worker would see nothing.
    Forcing the flag off here keeps log capture order-independent.
    """
    import structlog

    real_configure = structlog.configure

    def configure(**kwargs: object) -> None:
        kwargs["cache_logger_on_first_use"] = False
        real_configure(**kwargs)

    with patch.object(structlog, "configure", configure):
        yield


@pytest.fixture(autouse=True)
def _restore_structlog_config():
    """Put structlog's configuration back after every test.

    Module-level loggers bind at import to the processor *list object* in force
    then, and ``capture_logs()`` works by mutating the current list in place. A
    test that calls ``setup_logging()`` installs a new list, so every logger
    bound before it stops reaching later captures on that worker. Restoring the
    pre-test config (same list identity) after each test undoes that.
    """
    import structlog

    saved = structlog.get_config()
    yield
    structlog.configure(**saved)


@pytest.fixture(autouse=True, scope="session")
def _suppress_file_logging():
    """Prevent tests from writing to the production log file.

    Configures stdlib root logger to stderr-only at WARNING level,
    suppressing the file handler that setup_logging() would normally add.
    """
    import logging

    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(logging.WARNING)
    root.addHandler(handler)
    root.setLevel(logging.WARNING)


@pytest.fixture(scope="session")
def owner_url() -> Iterator[str]:
    """The table owner's URL for this worker's migrated PostgreSQL container.

    One container per pytest-xdist worker, migrated once. The owner bypasses
    the row-level security policies, so it is for seeding and for a test whose
    subject is the ``WHERE user_id`` predicate that the policies would hide.
    """
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:17-alpine") as pg:
        url = pg.get_connection_url().replace("psycopg2://", "psycopg://")
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", url)
            command.upgrade(alembic_config(), "head")
        with psycopg.connect(url.replace("+psycopg", "")) as conn:
            conn.execute(
                "CREATE ROLE mixd_app LOGIN PASSWORD 'mixd_app' IN ROLE mixd_readwrite"
            )
        yield url


@pytest.fixture(scope="session")
def postgres_url(owner_url: str) -> str:
    """The app's URL: a login role that the row-level security policies apply to."""
    return (
        make_url(owner_url)
        .set(username="mixd_app", password="mixd_app")
        .render_as_string(hide_password=False)
    )


@pytest.fixture(scope="session")
def _session_hooks(postgres_url: str) -> None:
    """Register what production registers with its first session factory.

    The harness builds sessions directly off an engine. Without this, the
    ``after_begin`` hook and the live-rows filter would apply only when an
    earlier test on the worker had built a factory.
    """
    create_session_factory(create_db_engine(postgres_url))


@pytest.fixture
def app_database(
    postgres_url: str,
    owner_url: str,
    _session_hooks: None,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Point code that opens its own sessions at the worker's database.

    The environment holds production's two URLs. Such code COMMITS, so a test
    deletes its own rows.
    """
    monkeypatch.setenv("DATABASE_URL", postgres_url)
    monkeypatch.setenv("MIGRATION_DATABASE_URL", owner_url)
    reset_engine_cache()
    yield
    reset_engine_cache()


@async_fixture(scope="session", loop_scope="session")
async def _test_engine(owner_url: str, _session_hooks: None):
    """Session-scoped engine behind ``db_session``.

    Creating an engine allocates a connection pool — doing that per-test
    is wasteful. Tests get isolation from savepoint rollback, not from
    separate engines.
    """
    engine = create_async_engine(owner_url)
    yield engine
    await engine.dispose()


@async_fixture
async def _owner_session(_test_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Isolated session as the table owner, with per-test savepoint rollback.

    Uses the nested transaction pattern for test isolation:
    1. Begin a transaction on the connection
    2. Bind a session to that connection
    3. Begin a nested savepoint
    4. Yield the session for the test
    5. Roll back the savepoint (undoes all test writes)
    6. Roll back the transaction

    This is dramatically faster than creating a new database per test
    because the schema is created once and shared across all tests.
    """
    async with _test_engine.connect() as conn:
        trans = await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False, autoflush=False)

        # Nested savepoint — test writes happen inside this
        nested = await conn.begin_nested()

        try:
            yield session
        finally:
            # Roll back the savepoint to undo test changes
            if nested.is_active:
                await nested.rollback()
            # Roll back the outer transaction
            if trans.is_active:
                await trans.rollback()
            await session.close()


@async_fixture
async def db_session(
    _owner_session: AsyncSession, request: pytest.FixtureRequest
) -> AsyncSession:
    """Isolated session as the app's role, limited to one user's rows.

    The user is ``TEST_USER_ID``, or the one in ``@pytest.mark.acting_user``.
    ``@pytest.mark.owner_role(reason)`` keeps the owner's rights instead. Inside
    a test, ``as_owner`` and ``acting_as`` (``tests.fixtures.tenants``) change
    who one block acts as, in the same transaction.
    """
    if request.node.get_closest_marker("owner_role") is None:
        marker = request.node.get_closest_marker("acting_user")
        limit_to_app_role(_owner_session, marker.args[0] if marker else TEST_USER_ID)
    return _owner_session


class TestDataTracker:
    """No-op stub — cleanup is handled by savepoint rollback.

    With PostgreSQL savepoint rollback, all test writes are automatically
    undone. This class preserves the call-site interface used by existing
    integration tests so they don't need to be rewritten.
    """

    def add_track(self, track_id: int) -> None: ...
    def add_playlist(self, playlist_id: int) -> None: ...
    def add_batch(self, batch_id: str) -> None: ...
    def add_user(self, user_id: str) -> None: ...
    def add_checkpoint(self, checkpoint_id: int) -> None: ...
    def add_connector_playlist(self, connector_playlist_id: int) -> None: ...


@pytest.fixture
def test_data_tracker() -> TestDataTracker:
    """Test data tracker — cleanup is handled by savepoint rollback.

    This fixture preserves the interface used by existing tests but
    doesn't perform explicit cleanup since the db_session fixture
    automatically rolls back all changes via savepoint.
    """
    return TestDataTracker()
