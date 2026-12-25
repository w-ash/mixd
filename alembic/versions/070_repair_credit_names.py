"""Take back the artist links that migration 061 made by position.

061 paired the names of a stored track with the ``artists`` dump of its payload
by position. The two can be in another order: the names "Disclosure, Flume"
beside a dump that says "Flume". A credit then got another artist's id, and the
artist minted from it got the wrong name.

The dump says which pairs are wrong: at the credit's position, it has the linked
id under another name. For each of them:

- the artist that has the wrong name takes the name of its service record;
- the song's credit loses its link;
- the stored credit takes the id that the dump gives its name, or none.

The last step of the next import links each credit whose record has an id.

Revision ID: 070_repair_credit_names
Revises: 069_artist_enriched_at
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "070_repair_credit_names"
down_revision: str | None = "069_artist_enriched_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FIND = """
    CREATE TEMPORARY TABLE wrong_credits ON COMMIT DROP AS
    SELECT c.id, c.connector_track_id, c.credited_name,
           c.connector_artist_id, ca.name AS real_name,
           (SELECT named.id
              FROM jsonb_array_elements(ct.raw_metadata->'artists') AS item
              JOIN connector_artists named
                ON named.connector_name = ct.connector_name
               AND named.connector_artist_identifier = item->>'id'
             WHERE lower(item->>'name') = lower(c.credited_name)
             LIMIT 1) AS right_artist_id
    FROM connector_track_artists c
    JOIN connector_artists ca ON ca.id = c.connector_artist_id
    JOIN connector_tracks ct ON ct.id = c.connector_track_id
    WHERE jsonb_typeof(ct.raw_metadata->'artists') = 'array'
      AND ct.raw_metadata->'artists'->c.position->>'id'
          = ca.connector_artist_identifier
      AND lower(ct.raw_metadata->'artists'->c.position->>'name')
          <> lower(c.credited_name)
"""

_RENAME = """
    UPDATE artists a
    SET name = w.real_name, updated_at = now()
    FROM artist_mappings m
    JOIN wrong_credits w ON w.connector_artist_id = m.connector_artist_id
    WHERE m.artist_id = a.id
      AND lower(a.name) = lower(w.credited_name)
"""

_UNLINK = """
    UPDATE track_artists ta
    SET artist_id = NULL, updated_at = now()
    FROM wrong_credits w
    JOIN track_mappings tm ON tm.connector_track_id = w.connector_track_id
    JOIN artist_mappings m ON m.connector_artist_id = w.connector_artist_id
    WHERE ta.track_id = tm.track_id
      AND ta.artist_id = m.artist_id
      AND lower(ta.credited_name) = lower(w.credited_name)
"""

_REPAIR = """
    UPDATE connector_track_artists c
    SET connector_artist_id = w.right_artist_id, updated_at = now()
    FROM wrong_credits w
    WHERE c.id = w.id
"""


def upgrade() -> None:
    # Every tenant's artists. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    for statement in (_FIND, _RENAME, _UNLINK, _REPAIR):
        op.execute(sa.text(statement))


def downgrade() -> None:
    """Nothing to restore: the links and the names were wrong."""
