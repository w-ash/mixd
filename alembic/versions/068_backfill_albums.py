"""Fill the album tables from the payloads and track rows already stored.

Set-based statements, no batching:

* **Connector side.** Mint ``connector_albums`` from the ``album`` dump the
  stored Spotify payloads carry, or the ``album_id`` of the older ones, then
  point ``connector_tracks`` at the records. Both tables are global, so RLS
  does not apply. No stored payload has album artists, cover art or a track
  position, and an import skips the tracks the library already has. The
  enrichment run fills those.
* **Canonical side.** Mint one album per user and service album, credit it, map
  the service album to it, and set ``tracks.album_id``. Two editions are two
  albums here, because no stored payload says whether it is an album or a
  single. The enrichment run asks, and joins them.

The statements live in ``src.infrastructure.persistence.database.backfills``
so that the integration tests can run them over rows of their own.

The canonical side covers every tenant, and RLS would filter it down to
whatever ``app.user_id`` happens to be. ``row_security = off`` turns that
filter into an error for a role the policies apply to. The ``NO FORCE``
bracket of 061 would instead lock every reader out of ``tracks`` until the
backfill ends.

``downgrade`` does nothing. Every row this wrote lives in a table or column
that 067's downgrade drops, and an album minted or enriched since cannot be
told from a backfilled one, so deleting here would lose it. Every statement
fills only what is absent, so running ``upgrade`` again is safe.

Plain DML, no ``CONCURRENTLY``: the release command runs over the Neon pooler
URL, where ``autocommit_block`` cannot run (see 049 and 051).

Revision ID: 068_backfill_albums
Revises: 067_album_tables
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from src.infrastructure.persistence.database.backfills import (
    backfill_albums_sql,
    backfill_connector_albums_sql,
    backfill_connector_track_albums_sql,
)

# revision identifiers, used by Alembic.
revision: str = "068_backfill_albums"
down_revision: str | None = "067_album_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # An import holds the rows that it wrote until it commits. No reader waits
    # behind this migration, but other imports do.
    op.execute(sa.text("SET LOCAL lock_timeout = '30s'"))
    # 067 made the columns and the table these statements join on. Without
    # statistics for them the planner expects a handful of rows and may pick a
    # nested loop over the whole library.
    op.execute(sa.text("ANALYZE connector_tracks, tracks"))
    every_row = {"connector_track_ids": None}
    _ = op.get_bind().execute(sa.text(backfill_connector_albums_sql()), every_row)
    op.execute(sa.text("ANALYZE connector_albums"))
    _ = op.get_bind().execute(sa.text(backfill_connector_track_albums_sql()), every_row)

    op.execute(sa.text("SET LOCAL row_security = off"))
    _ = op.get_bind().execute(sa.text(backfill_albums_sql()))


def downgrade() -> None:
    """Nothing to undo: 067's downgrade drops everything this filled."""
