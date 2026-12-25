"""Migration 073 on stored sign-ins: an Apple Music connection survives the rename.

Marked ``slow``: spins a dedicated container and runs the chain to 072 first.
"""

from datetime import UTC, datetime, timedelta
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "072_fill_name_keys"
_HEAD = "073_one_name_for_apple"
_NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)

pytestmark = pytest.mark.slow


def _sign_in(
    engine: sa.Engine, user_id: str, service: str, token: str, *, age: int = 0
) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO oauth_tokens (id, user_id, service, token_type,"
                " access_token, extra_data, created_at, updated_at)"
                " VALUES (:id, :user, :service, 'music_user_token', :token, '{}',"
                " :at, :at)"
            ),
            {
                "id": uuid.uuid7(),
                "user": user_id,
                "service": service,
                "token": token,
                "at": _NOW - timedelta(minutes=age),
            },
        )


def _sign_ins(engine: sa.Engine) -> set[tuple[str, str, str]]:
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text("SELECT user_id, service, access_token FROM oauth_tokens")
        )
        return {(row.user_id, row.service, row.access_token) for row in rows}


def test_a_stored_apple_sign_in_is_found_under_its_new_name(migration_db: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    _sign_in(engine, "u1", "apple_music", "first")
    _sign_in(engine, "u2", "apple_music", "second")
    _sign_in(engine, "u1", "spotify", "other")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO oauth_states (id, state, user_id, service, expires_at,"
                " created_at) VALUES (:id, 's', 'u1', 'apple_music', now(), now())"
            ),
            {"id": uuid.uuid7()},
        )

    command.upgrade(cfg, _HEAD)

    renamed = {
        ("u1", "apple", "first"),
        ("u2", "apple", "second"),
        ("u1", "spotify", "other"),
    }
    assert _sign_ins(engine) == renamed
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT service FROM oauth_states")) == "apple"

    # The older release still runs, and one user signs in with it once more.
    _sign_in(engine, "u2", "apple_music", "third", age=-1)
    command.downgrade(cfg, _PRE)

    assert _sign_ins(engine) == {
        ("u1", "apple_music", "first"),
        ("u2", "apple_music", "third"),
        ("u1", "spotify", "other"),
    }

    command.upgrade(cfg, _HEAD)

    assert _sign_ins(engine) == {
        ("u1", "apple", "first"),
        ("u2", "apple", "third"),
        ("u1", "spotify", "other"),
    }
    engine.dispose()
