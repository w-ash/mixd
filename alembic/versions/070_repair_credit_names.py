"""Take back the artist links that migration 061 made by position.

061 paired the names of a stored track with the ``artists`` dump of its payload
by position. The two can be in another order: the names "Disclosure, Flume"
beside a dump that says "Flume". A credit then got another artist's id, and the
artist minted from it got the wrong name.

The dump says which pairs are wrong: at the credit's position, it has the linked
id under another name. For each of them:

- the artist that has the wrong name takes the name of its service record, and
  loses a MusicBrainz identity that was found by the wrong name;
- the credits of the song and of its album lose their link;
- the stored credit takes the id that the dump gives its name, or none.

A name that contains the linked artist's own, such as "Jagwar Ma With Dreems",
keeps its link when the dump has no id for it: no service credits that name, so
nothing would link it again.

The last step of the next import links each credit whose record has an id, and
reads the records that lack one again.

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
           c.connector_artist_id, ca.name AS real_name, own.id AS right_artist_id,
           own.identifier IS NULL
             AND strpos(lower(c.credited_name), lower(ca.name)) > 0 AS keeps_link
    FROM connector_track_artists c
    JOIN connector_artists ca ON ca.id = c.connector_artist_id
    JOIN connector_tracks ct ON ct.id = c.connector_track_id
    LEFT JOIN LATERAL (
        SELECT item->>'id' AS identifier, named.id
        FROM jsonb_array_elements(ct.raw_metadata->'artists') AS item
        LEFT JOIN connector_artists named
          ON named.connector_name = ct.connector_name
         AND named.connector_artist_identifier = item->>'id'
        WHERE lower(item->>'name') = lower(c.credited_name)
          AND item->>'id' IS NOT NULL
        LIMIT 1
    ) AS own ON TRUE
    WHERE jsonb_typeof(ct.raw_metadata->'artists') = 'array'
      AND ct.raw_metadata->'artists'->c.position->>'id'
          = ca.connector_artist_identifier
      AND lower(ct.raw_metadata->'artists'->c.position->>'name')
          <> lower(c.credited_name)
"""

_FIND_MISNAMED = """
    CREATE TEMPORARY TABLE misnamed_artists ON COMMIT DROP AS
    SELECT DISTINCT ON (a.id) a.id, w.real_name
    FROM artists a
    JOIN artist_mappings m ON m.artist_id = a.id
    JOIN wrong_credits w ON w.connector_artist_id = m.connector_artist_id
    WHERE lower(a.name) = lower(w.credited_name)
    ORDER BY a.id, w.real_name
"""

_RENAME = """
    UPDATE artists a
    SET name = n.real_name, updated_at = now()
    FROM misnamed_artists n
    WHERE a.id = n.id
"""

_DROP_IDENTITY = """
    DELETE FROM artist_mappings m
    USING misnamed_artists n, connector_artists ca
    WHERE m.artist_id = n.id
      AND ca.id = m.connector_artist_id
      AND ca.connector_name = 'musicbrainz'
      AND lower(ca.name) <> lower(n.real_name)
"""

# Without ``enriched_at``, the artist is looked up again under its own name.
_LOOK_UP_AGAIN = """
    UPDATE artists a
    SET mbid = NULL, kind = NULL, enriched_at = NULL
    FROM misnamed_artists n
    WHERE a.id = n.id
      AND NOT EXISTS (
          SELECT 1 FROM artist_mappings m
          WHERE m.artist_id = a.id AND m.connector_name = 'musicbrainz'
      )
"""

_UNLINK_SONGS = """
    UPDATE track_artists ta
    SET artist_id = NULL, updated_at = now()
    FROM wrong_credits w
    JOIN track_mappings tm ON tm.connector_track_id = w.connector_track_id
    JOIN artist_mappings m ON m.connector_artist_id = w.connector_artist_id
    WHERE ta.track_id = tm.track_id
      AND ta.artist_id = m.artist_id
      AND lower(ta.credited_name) = lower(w.credited_name)
      AND NOT w.keeps_link
"""

_UNLINK_ALBUMS = """
    UPDATE album_artists aa
    SET artist_id = NULL, updated_at = now()
    FROM wrong_credits w
    JOIN artist_mappings m ON m.connector_artist_id = w.connector_artist_id
    WHERE aa.artist_id = m.artist_id
      AND lower(aa.credited_name) = lower(w.credited_name)
      AND NOT w.keeps_link
"""

_REPAIR = """
    UPDATE connector_track_artists c
    SET connector_artist_id = w.right_artist_id, updated_at = now()
    FROM wrong_credits w
    WHERE c.id = w.id
      AND NOT w.keeps_link
"""


def upgrade() -> None:
    # Every tenant's artists. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    for statement in (
        _FIND,
        _FIND_MISNAMED,
        _RENAME,
        _DROP_IDENTITY,
        _LOOK_UP_AGAIN,
        _UNLINK_SONGS,
        _UNLINK_ALBUMS,
        _REPAIR,
    ):
        op.execute(sa.text(statement))


def downgrade() -> None:
    """Nothing to restore: the links and the names were wrong."""
