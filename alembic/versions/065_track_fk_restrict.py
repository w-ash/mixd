"""Refuse to delete a track that a user's own data still points at.

A merge moves everything on the losing track to the winner and then deletes it.
Under row-level security the merge sees one user's rows, but a foreign key acts
on every row: ``ON DELETE CASCADE`` would delete another user's plays, likes or
tags without an error. ``RESTRICT`` makes the delete fail instead, as migration
051 did for ``track_mappings``.

Only the tables that a merge empties change. The others stay ``CASCADE``,
because their rows describe the losing track and go with it: ``track_artists``,
``match_reviews``, ``resolution_negatives`` and ``playlist_assignment_members``.
``playlist_tracks`` has no policy, so a merge sees and moves all of its rows.

PostgreSQL cannot change a referential action in place, so each key is dropped
and added again, which scans the table.

Revision ID: 065_track_fk_restrict
Revises: 064_unbounded_match_weight
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "065_track_fk_restrict"
down_revision: str | None = "064_unbounded_match_weight"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Table and column of each key.
_KEYS: tuple[tuple[str, str], ...] = (
    ("track_plays", "track_id"),
    ("connector_plays", "resolved_track_id"),
    ("track_likes", "track_id"),
    ("track_preferences", "track_id"),
    ("track_preference_events", "track_id"),
    ("track_metrics", "track_id"),
    ("track_tags", "track_id"),
    ("track_tag_events", "track_id"),
)


def _rebuild(ondelete: str) -> None:
    for table, column in _KEYS:
        name = op.f(f"fk_{table}_{column}_tracks")
        op.drop_constraint(name, table, type_="foreignkey")
        op.create_foreign_key(
            name, table, "tracks", [column], ["id"], ondelete=ondelete
        )


def upgrade() -> None:
    _rebuild("RESTRICT")


def downgrade() -> None:
    _rebuild("CASCADE")
