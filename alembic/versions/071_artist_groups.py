"""Let two artists be shown as one, and remember what the user said about them.

Each Spotify artist id makes an artist, so one act with two pages is two artists.
``artists.lead_id`` is the artist that another one is shown with. It is computed
from two things, so that each join can be taken back:

- ``artist_answers``: the user says that two artists are the same act, or not;
- ``artists.page_mbid``: the one MusicBrainz artist that all the Spotify pages of
  an artist lead to. ``mbid`` can come from the name alone, so it proves nothing.

``artists.name_key`` finds the artists that share a name. It is filled in here
with the code that writes it for a new artist. It can be NULL: the release before
this one still stores artists while this migration is deployed.

An identified artist was never asked for its page. Clearing its mark lets the
next page that shows it ask.

Revision ID: 071_artist_groups
Revises: 070_repair_credit_names
Create Date: 2026-12-25
"""

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from src.domain.matching.text_normalization import comparison_key

# revision identifiers, used by Alembic.
revision: str = "071_artist_groups"
down_revision: str | None = "070_repair_credit_names"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _add_artist_columns() -> None:
    op.add_column("artists", sa.Column("page_mbid", sa.String(64), nullable=True))
    op.add_column(
        "artists", sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.add_column("artists", sa.Column("name_key", sa.String(), nullable=True))
    op.create_foreign_key(
        op.f("fk_artists_lead_id_artists"),
        "artists",
        "artists",
        ["lead_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_artists_lead_is_another"), "artists", "lead_id <> id"
    )


def _fill_name_keys() -> None:
    connection = op.get_bind()
    artists: list[tuple[UUID, str]] = [
        (row.id, row.name)
        for row in connection.execute(sa.text("SELECT id, name FROM artists"))
    ]
    connection.execute(
        sa.text(
            "UPDATE artists SET name_key = named.key"
            " FROM unnest(CAST(:ids AS uuid[]), CAST(:keys AS text[]))"
            " AS named(id, key) WHERE artists.id = named.id"
        ),
        {
            "ids": [artist_id for artist_id, _ in artists],
            "keys": [comparison_key(name) for _, name in artists],
        },
    )


def _create_artist_answers() -> None:
    op.create_table(
        "artist_answers",
        sa.Column("user_id", sa.String(), nullable=False),
        # The smaller id first, so that a pair has one row.
        sa.Column("artist_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("other_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("same", sa.Boolean(), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "artist_id", "other_id", name=op.f("pk_artist_answers")
        ),
        sa.ForeignKeyConstraint(
            ["artist_id"],
            ["artists.id"],
            name=op.f("fk_artist_answers_artist_id_artists"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["other_id"],
            ["artists.id"],
            name=op.f("fk_artist_answers_other_id_artists"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "artist_id < other_id", name=op.f("ck_artist_answers_smaller_id_first")
        ),
    )
    op.create_index("ix_artist_answers_other", "artist_answers", ["other_id"])
    op.execute(sa.text("ALTER TABLE artist_answers ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE artist_answers FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            "CREATE POLICY user_isolation ON artist_answers FOR ALL "
            "USING (user_id = current_setting('app.user_id', TRUE))"
        )
    )


def upgrade() -> None:
    # Every tenant's artists. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    _add_artist_columns()
    _fill_name_keys()
    op.create_index("ix_artists_user_name_key", "artists", ["user_id", "name_key"])
    op.create_index(
        "ix_artists_lead",
        "artists",
        ["lead_id"],
        postgresql_where=sa.text("lead_id IS NOT NULL"),
    )
    op.create_index(
        "ix_artists_shown_as", "artists", [sa.text("COALESCE(lead_id, id)")]
    )
    op.execute(
        sa.text(
            "UPDATE artists SET enriched_at = NULL"
            " WHERE enriched_at IS NOT NULL AND mbid IS NOT NULL"
        )
    )
    _create_artist_answers()
    # The planner knows the values of an indexed expression only after this.
    op.execute(sa.text("ANALYZE artists"))


def downgrade() -> None:
    """Show each artist by itself again. The cleared marks only cost a lookup."""
    op.drop_table("artist_answers")
    op.drop_index("ix_artists_shown_as", table_name="artists")
    op.drop_index("ix_artists_lead", table_name="artists")
    op.drop_index("ix_artists_user_name_key", table_name="artists")
    op.drop_constraint(op.f("ck_artists_lead_is_another"), "artists", type_="check")
    op.drop_constraint(
        op.f("fk_artists_lead_id_artists"), "artists", type_="foreignkey"
    )
    op.drop_column("artists", "name_key")
    op.drop_column("artists", "lead_id")
    op.drop_column("artists", "page_mbid")
