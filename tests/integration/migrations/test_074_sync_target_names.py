"""Migration 074 on stored syncs: schedules, checkpoints and runs keep working.

Marked ``slow``: spins a dedicated container and runs the chain to 073 first.
"""

from datetime import UTC, datetime, timedelta
from typing import get_args
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from src.application.use_cases._shared.operation_groups import (
    OperationGroup,
    operation_types_in,
)
from src.application.use_cases._shared.sync_targets import sync_targets
from tests.fixtures.alembic_env import alembic_config

_PRE = "073_one_name_for_apple"
_HEAD = "074_sync_target_names"

pytestmark = pytest.mark.slow


def _schedule(
    engine: sa.Engine, user_id: str, target: str, due: datetime, *, age: int = 0
) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO schedules (id, user_id, sync_target, hour, minute,"
                " timezone, status, next_run_at, created_at, updated_at)"
                " VALUES (:id, :user, :target, 2, 0, 'UTC', 'enabled', :due, :at, :at)"
            ),
            {
                "id": uuid.uuid7(),
                "user": user_id,
                "target": target,
                "due": due,
                "at": datetime.now(UTC) - timedelta(minutes=age),
            },
        )


def _checkpoint(engine: sa.Engine, service: str, entity: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO sync_checkpoints (id, user_id, service, entity_type,"
                " poll_state, created_at, updated_at)"
                " VALUES (:id, 'u1', :service, :entity, '{}', now(), now())"
            ),
            {"id": uuid.uuid7(), "service": service, "entity": entity},
        )


def _run(engine: sa.Engine, operation_type: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO operation_runs (id, user_id, operation_type, started_at,"
                " status, counts, issues, initiated_by, created_at, updated_at)"
                " VALUES (:id, 'u1', :type, now(), 'complete', '{}', '[]', 'manual',"
                " now(), now())"
            ),
            {"id": uuid.uuid7(), "type": operation_type},
        )


def _values(engine: sa.Engine, query: str) -> list[tuple]:
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(sa.text(query))]


_SCHEDULES = "SELECT user_id, sync_target FROM schedules ORDER BY 1, 2"
_CHECKPOINTS = "SELECT service, entity_type FROM sync_checkpoints ORDER BY 1, 2"
_RUNS = "SELECT operation_type FROM operation_runs ORDER BY 1"


def test_a_stored_sync_goes_on_under_its_new_name(migration_db: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    now = datetime.now(UTC)
    _schedule(engine, "u1", "lastfm:likes", now)
    _schedule(engine, "u1", "spotify:likes", now)
    _schedule(engine, "u2", "lastfm:likes", now + timedelta(days=1))
    _checkpoint(engine, "lastfm", "likes")
    _checkpoint(engine, "lastfm", "plays")
    _checkpoint(engine, "spotify", "likes")
    for operation_type in (
        "export_lastfm_likes",
        "import_lastfm_history",
        "import_spotify_history",
        "sync:lastfm:likes",
        "sync:spotify:likes",
        "sync_playlist_link",
    ):
        _run(engine, operation_type)

    command.upgrade(cfg, _HEAD)

    renamed = [
        ("u1", "lastfm:likes_export"),
        ("u1", "spotify:likes"),
        ("u2", "lastfm:likes_export"),
    ]
    assert _values(engine, _SCHEDULES) == renamed
    # The older release switches off a due schedule whose target it doesn't know.
    # So the renamed one is not due while that release runs; no other one moves.
    due = dict(
        _values(engine, "SELECT user_id || sync_target, next_run_at FROM schedules")
    )
    assert due["u1lastfm:likes_export"] > now + timedelta(minutes=10)
    assert due["u2lastfm:likes_export"] == now + timedelta(days=1)
    assert due["u1spotify:likes"] == now
    assert _values(engine, _CHECKPOINTS) == [
        ("lastfm", "likes_export"),
        ("lastfm", "plays"),
        ("spotify", "likes"),
    ]
    assert _values(engine, _RUNS) == [
        ("import_play_file",),
        ("sync:lastfm:likes_export",),
        ("sync:lastfm:likes_export",),
        ("sync:lastfm:plays",),
        ("sync:spotify:likes",),
        ("sync_playlist_link",),
    ]
    # The new names are the ones that this release runs and lists.
    assert {target for _, target in renamed} <= set(sync_targets())
    listed = {t for g in get_args(OperationGroup) for t in operation_types_in(g)}
    assert {run for (run,) in _values(engine, _RUNS)} <= listed

    # The older release still runs, and one user schedules the export again there.
    _schedule(engine, "u1", "lastfm:likes", now, age=-1)
    _checkpoint(engine, "lastfm", "likes")
    command.downgrade(cfg, _PRE)

    assert _values(engine, _SCHEDULES) == [
        ("u1", "lastfm:likes"),
        ("u1", "spotify:likes"),
        ("u2", "lastfm:likes"),
    ]
    assert _values(engine, _CHECKPOINTS) == [
        ("lastfm", "likes"),
        ("lastfm", "plays"),
        ("spotify", "likes"),
    ]
    assert ("import_spotify_history",) in _values(engine, _RUNS)

    command.upgrade(cfg, _HEAD)

    assert _values(engine, _SCHEDULES) == renamed
    engine.dispose()
