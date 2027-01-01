"""Let a playlist have one rating rule, and keep what a run needs to know of each.

That is when it last ran, since when its playlist can't be read, and for each song that
it handled when that was added to the playlist. A removed rule stays, so that it can
come back with its songs. So only the rules that aren't removed have to differ.

A rule also keeps the name of its playlist, as the user's own account showed it. All
users share the stored playlists, so a user who lost one can't read its name there. For
a playlist that is out of the user's account already, the name stays unknown.

A playlist could have two rules with different ratings. The stronger rating won on
each run, so that rule stays.

The downgrade deletes the removed rules, and forgets when each song was added and the
names of playlists that are out of the user's account.

Revision ID: 080_one_rating_rule
Revises: 079_one_rating
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "080_one_rating_rule"
down_revision: str | None = "079_one_rating"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ONE_RATING = "uq_playlist_assignments_one_rating"
_ONE_OF_EACH = "uq_playlist_assignments_action"
_BY_RULE = "ix_playlist_assignment_members_assignment_id"
# A merge of two songs looks here for the song alone.
_SEARCHED_BY_SONG = ("playlist_assignment_members", "track_likes")
_ACTION = ["connector_playlist_id", "user_id", "action_type", "action_value"]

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

_KEEP_THE_NAME = """
    UPDATE playlist_assignments AS rule SET playlist_name = playlist.name
    FROM connector_playlists AS playlist
    JOIN user_connector_playlists AS seen ON seen.connector_playlist_id = playlist.id
    WHERE playlist.id = rule.connector_playlist_id AND seen.user_id = rule.user_id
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
        "playlist_assignments", sa.Column("playlist_name", sa.String(), nullable=True)
    )
    op.execute(sa.text(_KEEP_THE_NAME))
    for name in ("unreadable_since", "removed_at"):
        op.add_column(
            "playlist_assignments",
            sa.Column(name, sa.DateTime(timezone=True), nullable=True),
        )
    op.add_column(
        "playlist_assignment_members",
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_constraint(_ONE_OF_EACH, "playlist_assignments", type_="unique")
    op.create_index(
        _ONE_OF_EACH,
        "playlist_assignments",
        _ACTION,
        unique=True,
        postgresql_where=sa.text("removed_at IS NULL"),
    )
    op.create_index(
        _ONE_RATING,
        "playlist_assignments",
        ["connector_playlist_id", "user_id"],
        unique=True,
        postgresql_where=sa.text(
            "action_type = 'set_preference' AND removed_at IS NULL"
        ),
    )
    for table in _SEARCHED_BY_SONG:
        op.create_index(f"ix_{table}_track_id", table, ["track_id"])
    # The unique key starts with this column.
    op.drop_index(_BY_RULE, table_name="playlist_assignment_members")


def downgrade() -> None:
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.create_index(_BY_RULE, "playlist_assignment_members", ["assignment_id"])
    for table in _SEARCHED_BY_SONG:
        op.drop_index(f"ix_{table}_track_id", table_name=table)
    op.execute(sa.text("DELETE FROM playlist_assignments WHERE removed_at IS NOT NULL"))
    op.drop_index(_ONE_RATING, table_name="playlist_assignments")
    op.drop_index(_ONE_OF_EACH, table_name="playlist_assignments")
    op.create_unique_constraint(_ONE_OF_EACH, "playlist_assignments", _ACTION)
    op.drop_column("playlist_assignment_members", "added_at")
    for name in ("removed_at", "unreadable_since", "playlist_name", "last_run_at"):
        op.drop_column("playlist_assignments", name)
