"""Scripts that connect as the table owner name their target before they act.

The owner URL can point at a different database from ``DATABASE_URL``, and the
owner's sessions skip the session layer's default-user guard.
"""

import asyncio
from types import ModuleType

from click.testing import Result
import pytest
from sqlalchemy.exc import OperationalError
import typer
from typer.testing import CliRunner

from scripts import (
    audit_play_integrity,
    cleanup_mistenanted_spotify_tracks,
    find_duplicate_canonicals,
    reown_cross_tenant_tracks,
)
from tests.fixtures.root_logging import root_logging_unchanged

# Nothing listens on port 1, so a run that gets as far as connecting fails there.
_APP_URL = "postgresql://app:app-secret@127.0.0.1:1/app_db"
_OWNER_URL = "postgresql://owner:owner-secret@127.0.0.1:1/owner_db"

repair_scripts = pytest.mark.parametrize(
    "script", [reown_cross_tenant_tracks, cleanup_mistenanted_spotify_tracks]
)


@pytest.fixture(autouse=True)
def _two_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", _APP_URL)
    monkeypatch.setenv("MIGRATION_DATABASE_URL", _OWNER_URL)


def _run(script: ModuleType, *args: str, answer: str = "") -> Result:
    app = typer.Typer()
    app.command()(script.main)
    with root_logging_unchanged():
        return CliRunner().invoke(app, list(args), input=answer)


@repair_scripts
class TestRepairScripts:
    def test_refuses_the_default_user_on_a_remote_owner_host(
        self, script: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(
            "DATABASE_URL", "postgresql://app:app-secret@app.invalid/app_db"
        )
        monkeypatch.setenv(
            "MIGRATION_DATABASE_URL",
            "postgresql://owner:owner-secret@owner.invalid/owner_db",
        )

        result = _run(script, "--user", "default", "--apply", answer="y\n")

        assert result.exit_code == 1
        assert "Refusing" in result.output
        assert "owner.invalid" in result.output
        assert "secret" not in result.output

    def test_allows_the_default_user_on_a_local_owner_host(
        self, script: ModuleType
    ) -> None:
        result = _run(script, "--user", "default")

        assert "owner_db on 127.0.0.1 (local)" in result.output
        assert "REFUSED" not in result.output
        assert isinstance(result.exception, OperationalError)

    def test_apply_names_the_owner_database_and_stops_on_no(
        self, script: ModuleType
    ) -> None:
        result = _run(script, "--user", "alice", "--apply", answer="n\n")

        assert result.exit_code == 1
        assert "Aborted" in result.output
        assert "127.0.0.1" in result.output
        assert "owner_db" in result.output
        assert "app_db" not in result.output
        assert "secret" not in result.output

    def test_apply_connects_after_yes(self, script: ModuleType) -> None:
        result = _run(script, "--user", "alice", "--apply", answer="y\n")

        assert "Write to this database?" in result.output
        assert "Aborted" not in result.output
        assert isinstance(result.exception, OperationalError)

    def test_a_dry_run_asks_nothing(self, script: ModuleType) -> None:
        result = _run(script, "--user", "alice")

        assert "owner_db" in result.output
        assert isinstance(result.exception, OperationalError)


@pytest.mark.parametrize("script", [audit_play_integrity, find_duplicate_canonicals])
def test_read_only_scripts_name_the_owner_database(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.argv", ["script"])

    with root_logging_unchanged(), pytest.raises(OperationalError):
        asyncio.run(script.main())

    out = capsys.readouterr().out
    assert "127.0.0.1" in out
    assert "owner_db" in out
    assert "secret" not in out
