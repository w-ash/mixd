"""Say when MusicBrainz last answered for an artist.

``artists.enriched_at`` is what ``albums.enriched_at`` is for albums: NULL until
the services answered. It is added with no default, so no row is rewritten.

The albums that a run looked at and did not identify were searched by name
alone. Clearing their mark lets the next page that shows one ask by barcode.

Revision ID: 069_artist_enriched_at
Revises: 068_backfill_albums
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "069_artist_enriched_at"
down_revision: str | None = "068_backfill_albums"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "artists",
        sa.Column("enriched_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Every tenant's albums. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(
        sa.text(
            "UPDATE albums SET enriched_at = NULL"
            " WHERE enriched_at IS NOT NULL AND release_group_mbid IS NULL"
        )
    )


def downgrade() -> None:
    """Drop the column. The albums' marks stay cleared: they are only asked again."""
    op.drop_column("artists", "enriched_at")
