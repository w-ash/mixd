"""One name for each sync: ``<service>:<what it moves>``, also in the run log.

The likes that mixd sends to Last.fm become ``lastfm:likes_export``, on the
schedule and on the checkpoint, so that a service can import likes too. A run by
hand gets the operation type of a scheduled one.

The release before this one still runs while this does. It switches a schedule off
when it is due and its target is unknown, so a renamed schedule waits until that
release is gone. It lists the renamed runs as "Operation".

Revision ID: 074_sync_target_names
Revises: 073_one_name_for_apple
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "074_sync_target_names"
down_revision: str | None = "073_one_name_for_apple"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUN_TYPES = {
    "import_lastfm_history": "sync:lastfm:plays",
    "import_spotify_recent": "sync:spotify:plays",
    "import_apple_recent": "sync:apple:plays",
    "import_spotify_likes": "sync:spotify:likes",
    "export_lastfm_likes": "sync:lastfm:likes_export",
    "sync:lastfm:likes": "sync:lastfm:likes_export",
    "import_spotify_history": "import_play_file",
}
# A scheduled run and one by hand have one name now, so the way back gives both
# the name of the scheduled one, which the older release knows.
_OLD_RUN_TYPES = {
    "sync:lastfm:likes_export": "sync:lastfm:likes",
    "import_play_file": "import_spotify_history",
}


def _rename_likes(old: str, new: str) -> None:
    """Rename what Last.fm's likes are called, on schedules and checkpoints.

    The release that is on its way out can store a row under its own name after
    this ran. On the next change of direction the newer row wins.
    """
    names = {"old": old, "new": new}
    for table, column, scope in (
        ("schedules", "sync_target", ""),
        ("sync_checkpoints", "entity_type", " AND service = 'lastfm'"),
    ):
        prefix = "lastfm:" if table == "schedules" else ""
        bound = {key: prefix + name for key, name in names.items()}
        op.execute(
            sa.text(
                f"DELETE FROM {table} AS stale USING {table} AS kept"
                f" WHERE stale.user_id = kept.user_id"
                f" AND stale.{column} IN (:old, :new)"
                f" AND kept.{column} IN (:old, :new)"
                f"{scope.replace('service', 'stale.service')}"
                f"{scope.replace('service', 'kept.service')}"
                " AND (stale.updated_at, stale.id) < (kept.updated_at, kept.id)"
            ).bindparams(**bound)
        )
        op.execute(
            sa.text(
                f"UPDATE {table} SET {column} = :new WHERE {column} = :old{scope}"
            ).bindparams(**bound)
        )


def _rename_runs(names: dict[str, str]) -> None:
    for old, new in names.items():
        op.execute(
            sa.text(
                "UPDATE operation_runs SET operation_type = :new"
                " WHERE operation_type = :old"
            ).bindparams(old=old, new=new)
        )


def upgrade() -> None:
    # Every tenant's rows. ``row_security = off`` makes a policy an error where it
    # would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    _rename_likes("likes", "likes_export")
    op.execute(
        sa.text(
            "UPDATE schedules"
            " SET next_run_at = GREATEST(next_run_at, now() + interval '15 minutes')"
            " WHERE sync_target = 'lastfm:likes_export'"
        )
    )
    _rename_runs(_RUN_TYPES)


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL row_security = off"))
    _rename_likes("likes_export", "likes")
    _rename_runs(_OLD_RUN_TYPES)
