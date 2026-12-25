"""Remember the songs that a service was asked for and has no id for.

``resolution_negatives`` gets a third kind, ``not_on_service``. Such a row names the
song in ``candidate_track_id`` and no connector track, and there is one for each
user, song and service.

The release before this one still runs while this does. It writes and reads its own
two kinds only, and names them wherever it looks for a row.

Revision ID: 075_song_not_on_service
Revises: 074_sync_target_names
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "075_song_not_on_service"
down_revision: str | None = "074_sync_target_names"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "resolution_negatives"
# Alembic put the naming convention's prefix before the name in migration 045.
_CHECK = "ck_resolution_negatives_ck_resolution_negatives_kind_candidate"
_INDEX = "uq_resolution_negatives_not_on_service"
_TWO_KINDS = (
    "(kind = 'no_match' AND candidate_track_id IS NULL) "
    "OR (kind = 'rejected_pair' AND candidate_track_id IS NOT NULL)"
)
_THREE_KINDS = (
    "(kind = 'no_match' AND connector_track_id IS NOT NULL"
    " AND candidate_track_id IS NULL) "
    "OR (kind = 'rejected_pair' AND connector_track_id IS NOT NULL"
    " AND candidate_track_id IS NOT NULL) "
    "OR (kind = 'not_on_service' AND connector_track_id IS NULL"
    " AND candidate_track_id IS NOT NULL)"
)


def _replace_check(condition: str) -> None:
    op.execute(sa.text(f"ALTER TABLE {_TABLE} DROP CONSTRAINT {_CHECK}"))
    op.execute(
        sa.text(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK} CHECK ({condition})")
    )


def upgrade() -> None:
    op.alter_column(_TABLE, "connector_track_id", nullable=True)
    _replace_check(_THREE_KINDS)
    op.create_index(
        _INDEX,
        _TABLE,
        ["user_id", "candidate_track_id", "connector_name"],
        unique=True,
        postgresql_where=sa.text("kind = 'not_on_service'"),
    )


def downgrade() -> None:
    # Every tenant's rows. ``row_security = off`` makes a policy an error where it
    # would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(sa.text(f"DELETE FROM {_TABLE} WHERE kind = 'not_on_service'"))
    op.drop_index(_INDEX, table_name=_TABLE)
    _replace_check(_TWO_KINDS)
    op.alter_column(_TABLE, "connector_track_id", nullable=False)
