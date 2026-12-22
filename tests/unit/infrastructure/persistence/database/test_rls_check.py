"""The startup check must never stop the app from starting."""

import pytest
from structlog.testing import capture_logs

from src.infrastructure.persistence.database.db_connection import reset_engine_cache
from src.infrastructure.persistence.database.rls_check import log_rls_enforcement


async def test_an_unreachable_database_is_logged_and_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:secret@127.0.0.1:1/db")
    reset_engine_cache()
    try:
        with capture_logs() as logs:
            await log_rls_enforcement()
    finally:
        reset_engine_cache()

    [entry] = [e for e in logs if e["log_level"] == "warning"]
    assert entry["event"] == "Could not check row-level security"
    assert entry["error_type"] == "OperationalError"
    assert "secret" not in str(logs)
