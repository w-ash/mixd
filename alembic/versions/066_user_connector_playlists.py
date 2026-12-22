"""Record which user has seen which connector playlist.

``connector_playlists`` is one cache for all users, so it has no owner column and
no policy. Reads on behalf of a user join this table, which has both.

The table starts empty, because no older row proves that the service showed a
playlist to a user. A user's first listing or fetch fills it.

An assignment is now unique per user. Without the user in the key, only one user
could make a given assignment on a playlist that several users share. The
downgrade restores the narrow key, and fails if two users have made the same
assignment since.

Revision ID: 066_user_connector_playlists
Revises: 065_track_fk_restrict
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "066_user_connector_playlists"
down_revision: str | None = "065_track_fk_restrict"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "user_connector_playlists"
_ASSIGNMENT_KEY = "uq_playlist_assignments_action"


def _rebuild_assignment_key(*columns: str) -> None:
    op.drop_constraint(_ASSIGNMENT_KEY, "playlist_assignments", type_="unique")
    op.create_unique_constraint(_ASSIGNMENT_KEY, "playlist_assignments", [*columns])


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column(
            "connector_playlist_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column("listed", sa.Boolean(), nullable=False),
        sa.Column("tracks_snapshot_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_connector_playlists")),
        sa.ForeignKeyConstraint(
            ["connector_playlist_id"],
            ["connector_playlists.id"],
            name="fk_user_connector_playlists_connector_playlist_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "user_id", "connector_playlist_id", name="uq_user_connector_playlists_pair"
        ),
    )
    op.create_index(
        "ix_user_connector_playlists_connector_playlist_id",
        _TABLE,
        ["connector_playlist_id"],
    )

    op.execute(sa.text(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            f"CREATE POLICY user_isolation ON {_TABLE} FOR ALL "
            "USING (user_id = current_setting('app.user_id', TRUE))"
        )
    )

    _rebuild_assignment_key(
        "connector_playlist_id", "user_id", "action_type", "action_value"
    )


def downgrade() -> None:
    _rebuild_assignment_key("connector_playlist_id", "action_type", "action_value")
    op.drop_table(_TABLE)
