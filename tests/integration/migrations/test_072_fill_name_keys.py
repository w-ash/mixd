"""Migration 072 on a library: only the artists without a name key get one.

The integration harness migrates an empty database, so no other test shows that
the release before migration 071 can store artists beside both.

Marked ``slow``: spins a dedicated container and runs the chain to 071 first.
"""

import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "071_artist_groups"
_HEAD = "072_fill_name_keys"

pytestmark = pytest.mark.slow


def _store_as_before_071(engine: sa.Engine, user_id: str, name: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO artists (id, user_id, name, created_at, updated_at) "
                "VALUES (:id, :user, :name, now(), now())"
            ),
            {"id": uuid.uuid7(), "user": user_id, "name": name},
        )


def _keys(engine: sa.Engine) -> dict[str, str | None]:
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT name, name_key FROM artists"))
        return dict(rows.tuples().all())


def test_the_artists_of_the_older_release_get_their_key(migration_db: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    _store_as_before_071(engine, "u1", "The Beatles")
    _store_as_before_071(engine, "u2", "Björk")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO artists (id, user_id, name, name_key, created_at, "
                "updated_at) VALUES (:id, 'u1', 'Mono', 'as stored', now(), now())"
            ),
            {"id": uuid.uuid7()},
        )

    command.upgrade(cfg, _HEAD)

    filled = {"The Beatles": "beatles", "Björk": "bjork", "Mono": "as stored"}
    assert _keys(engine) == filled

    # The older release still runs when both migrations are deployed together.
    _store_as_before_071(engine, "u1", "Low")
    assert _keys(engine) == filled | {"Low": None}

    command.downgrade(cfg, _PRE)
    command.upgrade(cfg, _HEAD)

    assert _keys(engine) == filled | {"Low": "low"}
    engine.dispose()
