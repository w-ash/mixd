"""Give an album's format, release date and covers columns of their own.

They were read out of ``connector_albums.raw_metadata``, in Spotify's words. The
columns are filled from there, and every service states them in one way.

An earlier release doesn't know the columns, and it can run after this migration:
while a deploy drains it, or because somebody goes back to it. It marks an album as
looked up, and leaves the columns empty. So the mark counts only with
``albums.lookup_version``, which that release leaves empty too. The next page that
shows such an album looks it up again, and Spotify's payload is stored already.

The albums that are marked today get the version, but not those that an earlier
lookup left open: one with an Apple edition, because only Spotify was asked, and
two with one barcode, because they were never compared.

Revision ID: 078_album_facts
Revises: 077_playlist_cover_and_count
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from src.infrastructure.persistence.database.backfills import fill_album_facts_sql

# revision identifiers, used by Alembic.
revision: str = "078_album_facts"
down_revision: str | None = "077_playlist_cover_and_count"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# An edition is mapped to the album, or a song of the album is on it. No stored
# payload fills the columns of an Apple edition, also of one that was read before a
# downgrade.
_MARKS_THAT_COUNT = """
    UPDATE albums SET lookup_version = 1
    WHERE enriched_at IS NOT NULL AND id NOT IN (
        SELECT m.album_id
        FROM album_mappings m
        JOIN connector_albums edition ON edition.id = m.connector_album_id
        WHERE edition.connector_name = 'apple'
        UNION
        SELECT t.album_id
        FROM tracks t
        JOIN track_mappings tm ON tm.track_id = t.id AND tm.superseded_at IS NULL
        JOIN connector_tracks song ON song.id = tm.connector_track_id
        JOIN connector_albums edition ON edition.id = song.connector_album_id
        WHERE edition.connector_name = 'apple'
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
    # First, because a page reads its albums before their editions.
    op.add_column("albums", sa.Column("lookup_version", sa.SmallInteger()))
    op.add_column("connector_albums", sa.Column("format", sa.String(), nullable=True))
    op.add_column(
        "connector_albums", sa.Column("release_date", sa.String(), nullable=True)
    )
    op.add_column(
        "connector_albums", sa.Column("covers", postgresql.JSONB(), nullable=True)
    )
    _ = op.get_bind().execute(
        sa.text(fill_album_facts_sql()), {"connector_album_ids": None}
    )
    # Every tenant's albums. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(sa.text(_MARKS_THAT_COUNT))


def downgrade() -> None:
    """Drop the columns. An upgrade fills Spotify's again, and asks Apple again."""
    op.drop_column("albums", "lookup_version")
    op.drop_column("connector_albums", "covers")
    op.drop_column("connector_albums", "release_date")
    op.drop_column("connector_albums", "format")
