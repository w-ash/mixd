"""Migration 076 on stored schedules: Apple's plays are polled, others stay.

Marked ``slow``: spins a dedicated container and runs the chain to 075 first.
"""

from datetime import UTC, datetime, timedelta
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "075_song_not_on_service"
_HEAD = "076_apple_plays_polled"

pytestmark = pytest.mark.slow


def _schedule(
    engine: sa.Engine,
    user_id: str,
    target: str,
    *,
    due: datetime,
    day_of_week: int | None = None,
    status: str = "enabled",
) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO schedules (id, user_id, sync_target, hour, minute,"
                " day_of_week, timezone, status, next_run_at, created_at, updated_at)"
                " VALUES (:id, :user, :target, 2, 15, :day, 'UTC', :status, :due,"
                " now(), now())"
            ),
            {
                "id": uuid.uuid7(),
                "user": user_id,
                "target": target,
                "day": day_of_week,
                "status": status,
                "due": due,
            },
        )


def _cadences(engine: sa.Engine) -> dict[str, tuple]:
    query = (
        "SELECT user_id || ' ' || sync_target, hour, minute, day_of_week,"
        " interval_minutes, status FROM schedules"
    )
    with engine.connect() as conn:
        return {key: tuple(rest) for key, *rest in conn.execute(sa.text(query))}


def _due(engine: sa.Engine) -> dict[str, datetime]:
    query = "SELECT user_id || ' ' || sync_target, next_run_at FROM schedules"
    with engine.connect() as conn:
        return {row[0]: row[1] for row in conn.execute(sa.text(query))}


def _retry_indexes(engine: sa.Engine) -> set[str]:
    names = {i["name"] for i in sa.inspect(engine).get_indexes("connector_plays")}
    return {name for name in names if name and name.endswith("_song")}


def test_apple_plays_get_an_interval_and_nothing_else_changes(
    migration_db: str,
) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    now = datetime.now(UTC)
    soon, later = now + timedelta(minutes=5), now + timedelta(days=6)
    _schedule(engine, "daily", "apple:plays", due=soon)
    _schedule(engine, "weekly", "apple:plays", due=later, day_of_week=3)
    _schedule(engine, "off", "apple:plays", due=later, day_of_week=0, status="disabled")
    _schedule(engine, "weekly", "lastfm:plays", due=later, day_of_week=3)

    command.upgrade(cfg, _HEAD)

    polled = {
        "daily apple:plays": (2, 15, None, 30, "enabled"),
        "weekly apple:plays": (2, 15, None, 30, "enabled"),
        "off apple:plays": (2, 15, None, 30, "disabled"),
        "weekly lastfm:plays": (2, 15, 3, None, "enabled"),
    }
    assert _cadences(engine) == polled
    indexes = {"ix_connector_plays_without_song", "ix_connector_plays_with_song"}
    assert _retry_indexes(engine) == indexes
    due = _due(engine)
    assert due["daily apple:plays"] == soon
    assert due["weekly apple:plays"] < now + timedelta(hours=1)
    assert due["weekly lastfm:plays"] == later

    command.downgrade(cfg, _PRE)

    assert _cadences(engine) == {
        "daily apple:plays": (2, 15, None, None, "enabled"),
        "weekly apple:plays": (2, 15, None, None, "enabled"),
        "off apple:plays": (2, 15, None, None, "disabled"),
        "weekly lastfm:plays": (2, 15, 3, None, "enabled"),
    }
    assert _retry_indexes(engine) == set()

    command.upgrade(cfg, _HEAD)

    assert _cadences(engine) == polled
    assert _retry_indexes(engine) == indexes
    engine.dispose()
