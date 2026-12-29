"""Let a playlist have one rating rule, and keep what a run needs to know of each.

That is when it last ran, and if it leaves the songs that its first run finds.

A playlist could have two rules with different ratings. The stronger rating won on
each run, so that rule stays.

Revision ID: 080_one_rating_rule
Revises: 078_album_facts
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "080_one_rating_rule"
down_revision: str | None = "078_album_facts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "uq_playlist_assignments_one_rating"

_KEEP_THE_STRONGEST = """
    DELETE FROM playlist_assignments
    WHERE id IN (
        SELECT id FROM (
            SELECT id, row_number() OVER (
                PARTITION BY user_id, connector_playlist_id
                ORDER BY array_position(
                    ARRAY['star', 'yah', 'hmm', 'skip', 'nah'], action_value::text
                )
            ) AS place
            FROM playlist_assignments
            WHERE action_type = 'set_preference'
        ) AS ranked
        WHERE place > 1
    )
"""

# Each run stored all the songs that it found, so their date is that of the last run.
_FILL_LAST_RUN = """
    UPDATE playlist_assignments AS rule SET last_run_at = ran.at
    FROM (
        SELECT assignment_id, max(synced_at) AS at
        FROM playlist_assignment_members GROUP BY assignment_id
    ) AS ran
    WHERE ran.assignment_id = rule.id
"""


def upgrade() -> None:
    # Every tenant's rows. ``row_security = off`` makes a policy an error where it
    # would hide a row.
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(sa.text(_KEEP_THE_STRONGEST))
    op.add_column(
        "playlist_assignments",
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(sa.text(_FILL_LAST_RUN))
    op.add_column(
        "playlist_assignments",
        sa.Column(
            "only_songs_added_later",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.create_index(
        _INDEX,
        "playlist_assignments",
        ["connector_playlist_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("action_type = 'set_preference'"),
    )


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="playlist_assignments")
    op.drop_column("playlist_assignments", "only_songs_added_later")
    op.drop_column("playlist_assignments", "last_run_at")
