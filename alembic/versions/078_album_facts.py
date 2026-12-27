"""Give an album's format, release date and covers columns of their own.

They were read out of ``connector_albums.raw_metadata``, in Spotify's words. The
columns are filled from there, and every service states them in one way.

The release before this one doesn't know the columns, and it can run while this
does. An album that it stores in that time has them empty until an import or a
lookup states them again.

An album with an unread Apple edition was looked up when only Spotify was asked,
and two albums with one barcode were never compared. Clearing their marks lets
the next page that shows one ask again.

Revision ID: 078_album_facts
Revises: 076_apple_plays_polled
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from src.infrastructure.persistence.database.backfills import fill_album_facts_sql

# revision identifiers, used by Alembic.
revision: str = "078_album_facts"
down_revision: str | None = "076_apple_plays_polled"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# An edition is mapped to the album, or a song of the album is on it.
_ASK_AGAIN = """
    UPDATE albums SET enriched_at = NULL
    WHERE enriched_at IS NOT NULL AND id IN (
        SELECT m.album_id
        FROM album_mappings m
        JOIN connector_albums edition ON edition.id = m.connector_album_id
        WHERE edition.connector_name = 'apple' AND edition.barcode IS NULL
        UNION
        SELECT t.album_id
        FROM tracks t
        JOIN track_mappings tm ON tm.track_id = t.id AND tm.superseded_at IS NULL
        JOIN connector_tracks song ON song.id = tm.connector_track_id
        JOIN connector_albums edition ON edition.id = song.connector_album_id
        WHERE edition.connector_name = 'apple' AND edition.barcode IS NULL
          AND t.album_id IS NOT NULL
        UNION
        SELECT m.album_id
        FROM album_mappings m
        JOIN connector_albums edition ON edition.id = m.connector_album_id
        JOIN connector_albums twin ON twin.barcode = edition.barcode
        JOIN album_mappings other
          ON other.connector_album_id = twin.id AND other.user_id = m.user_id
         AND other.album_id <> m.album_id
    )
"""


def upgrade() -> None:
    # An import holds the rows that it wrote until it commits, and every reader
    # would wait behind this one.
    op.execute(sa.text("SET LOCAL lock_timeout = '30s'"))
    op.add_column("connector_albums", sa.Column("format", sa.String(), nullable=True))
    op.add_column(
        "connector_albums", sa.Column("release_date", sa.String(), nullable=True)
    )
    op.add_column(
        "connector_albums", sa.Column("covers", postgresql.JSONB(), nullable=True)
    )
    _ = op.get_bind().execute(
        sa.text(fill_album_facts_sql()), {"connector_track_ids": None}
    )
    # Every tenant's albums. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(sa.text(_ASK_AGAIN))


def downgrade() -> None:
    """Drop the columns. The cleared marks only cost a lookup.

    An album stored since keeps no format, date or cover until it is read again.
    """
    op.drop_column("connector_albums", "covers")
    op.drop_column("connector_albums", "release_date")
    op.drop_column("connector_albums", "format")
