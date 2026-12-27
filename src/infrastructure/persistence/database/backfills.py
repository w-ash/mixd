"""Set-based backfills whose SQL the test suite runs directly.

Integration tests start from a migrated, empty database, so a backfill written
inline in a migration is untestable: it ran before there were rows. Each
statement lives here as a string that the migration executes and the tests run
again over rows of their own.
"""


def backfill_track_artists_sql() -> str:
    """Expand ``tracks.artists`` JSONB into one ``track_artists`` row per credit.

    The JSONB is ``{"names": [...]}`` and carries nothing else, so only
    ``position`` (from the ordinality, zero-based) and ``credited_name`` are
    filled; join phrases and roles arrive later from MusicBrainz.

    ``artist_id`` is NULL for every credit, including the Various Artists
    sentinel. The sentinel never becomes an artist — it is an album-level flag,
    not a favouritable entity — and minting canonical artists for the rest is
    the import's job, not the backfill's.

    ``ON CONFLICT (track_id, position) DO NOTHING`` makes re-running converge:
    the credit at a given position is already there or it is not.
    """
    return """
        INSERT INTO track_artists (
            id, user_id, track_id, artist_id, position, credited_name,
            created_at, updated_at
        )
        SELECT gen_random_uuid(), t.user_id, t.id, NULL, a.ord - 1, a.name,
               now(), now()
        FROM tracks t,
             jsonb_array_elements_text(t.artists->'names')
                 WITH ORDINALITY AS a(name, ord)
        ON CONFLICT (track_id, position) DO NOTHING
    """


def backfill_connector_artists_sql() -> str:
    """Mint the ``connector_artists`` rows the stored payloads' ``artists`` dumps name.

    A Spotify payload dumps its ``artists`` as ``[{"id", "name", ...}]``; every
    distinct ``(connector, id)`` with a name becomes one record whose
    ``raw_metadata`` is that dump. A payload whose ``artists`` is not an array
    of objects with ids (Apple, Last.fm, Tidal, MusicBrainz) mints nothing.

    ``ON CONFLICT DO NOTHING`` on the identity key: a record the import
    already wrote keeps its own payload, and re-running converges.
    """
    return """
        INSERT INTO connector_artists (
            id, connector_name, connector_artist_identifier, name, raw_metadata,
            last_updated, created_at, updated_at
        )
        SELECT DISTINCT ON (ct.connector_name, a.item->>'id')
               gen_random_uuid(), ct.connector_name, a.item->>'id',
               a.item->>'name', a.item, now(), now(), now()
        FROM connector_tracks ct,
             jsonb_array_elements(
                 CASE WHEN jsonb_typeof(ct.raw_metadata->'artists') = 'array'
                      THEN ct.raw_metadata->'artists' ELSE '[]'::jsonb END
             ) AS a(item)
        WHERE jsonb_typeof(a.item) = 'object'
          AND a.item->>'id' IS NOT NULL
          AND a.item->>'name' IS NOT NULL
        ON CONFLICT (connector_name, connector_artist_identifier) DO NOTHING
    """


def backfill_connector_track_artists_sql() -> str:
    """Expand ``connector_tracks.artists`` JSONB into ``connector_track_artists`` rows.

    One row per name in ``{"names": [...]}``, ``position`` from the
    ordinality. ``connector_artist_id`` joins to the record
    :func:`backfill_connector_artists_sql` minted from the ``artists`` dump at
    the same position, and is NULL where the dump has no id there. Join
    phrases and roles are not in the JSONB; the next import writes them.

    ``ON CONFLICT (connector_track_id, position) DO NOTHING`` makes re-running
    converge, and leaves a credit the import already wrote untouched.
    """
    return """
        INSERT INTO connector_track_artists (
            id, connector_track_id, connector_artist_id, position, credited_name,
            created_at, updated_at
        )
        SELECT gen_random_uuid(), ct.id, ca.id, a.ord - 1, a.name, now(), now()
        FROM connector_tracks ct
        CROSS JOIN LATERAL jsonb_array_elements_text(
            CASE WHEN jsonb_typeof(ct.artists->'names') = 'array'
                 THEN ct.artists->'names' ELSE '[]'::jsonb END
        ) WITH ORDINALITY AS a(name, ord)
        LEFT JOIN connector_artists ca
          ON ca.connector_name = ct.connector_name
         AND ca.connector_artist_identifier =
             ct.raw_metadata->'artists'->(a.ord::int - 1)->>'id'
        ON CONFLICT (connector_track_id, position) DO NOTHING
    """


def backfill_connector_albums_sql() -> str:
    """Mint the ``connector_albums`` rows the stored payloads name.

    A Spotify payload has one of two shapes. The full one dumps its album as
    ``{"id", "name", ...}``. The older one is ``{"album_id", "explicit"}``, and
    the title is in the row's own ``album`` column. Every distinct
    ``(connector, id)`` with a title becomes one record, whose
    ``raw_metadata`` is the most recent dump, or the id and the title where no
    row has a dump. The match path stores the album *name* under ``album``,
    hence the type guard.

    No stored payload carries album artists or cover art, and an import does
    not visit a track the library already has. Album
    enrichment fills them.

    ``ON CONFLICT DO NOTHING`` on the identity key: a record the import
    already wrote keeps its own payload, and re-running converges.

    ``:connector_track_ids`` keeps the statement to some rows, for the
    placement after an import, and NULL is all of them.
    """
    return """
        INSERT INTO connector_albums (
            id, connector_name, connector_album_identifier, title, raw_metadata,
            last_updated, created_at, updated_at
        )
        SELECT DISTINCT ON (ct.connector_name, a.item->>'id')
               gen_random_uuid(), ct.connector_name, a.item->>'id',
               a.item->>'name', a.item, now(), now(), now()
        FROM connector_tracks ct
        CROSS JOIN LATERAL (
            SELECT jsonb_typeof(ct.raw_metadata->'album') = 'object' AS is_dump
        ) AS shape
        CROSS JOIN LATERAL (
            SELECT CASE WHEN shape.is_dump THEN ct.raw_metadata->'album'
                        ELSE jsonb_build_object(
                            'id', ct.raw_metadata->>'album_id', 'name', ct.album
                        )
                   END AS item
        ) AS a
        WHERE a.item->>'id' <> '' AND a.item->>'name' <> ''
          AND (CAST(:connector_track_ids AS uuid[]) IS NULL
               OR ct.id = ANY(:connector_track_ids))
        ORDER BY ct.connector_name, a.item->>'id',
                 (shape.is_dump IS TRUE) DESC, ct.last_updated DESC
        ON CONFLICT (connector_name, connector_album_identifier) DO NOTHING
    """


def backfill_connector_track_albums_sql() -> str:
    """Point ``connector_tracks`` at the album record its payload names.

    Reads both payload shapes of :func:`backfill_connector_albums_sql`. The
    dump of a relinked track describes the current id, so a row stored under
    the requested id states no album and stays unlinked. Only an empty link is
    filled. No stored payload has a disc or track number; album enrichment
    fills those. ``:connector_track_ids`` is as there.
    """
    return """
        UPDATE connector_tracks ct
        SET connector_album_id = ca.id
        FROM connector_albums ca
        WHERE ct.connector_album_id IS NULL
          AND ca.connector_name = ct.connector_name
          AND ca.connector_album_identifier = COALESCE(
              ct.raw_metadata->'album'->>'id', ct.raw_metadata->>'album_id'
          )
          AND COALESCE(ct.raw_metadata->>'id', ct.connector_track_identifier)
              = ct.connector_track_identifier
          AND (CAST(:connector_track_ids AS uuid[]) IS NULL
               OR ct.id = ANY(:connector_track_ids))
    """


def fill_album_facts_sql() -> str:
    """Copy what the stored album payloads state into the columns for it.

    The payloads are Spotify's album objects, and Tidal's two keys of the same
    names. A column that has a value keeps it, so re-running converges, and a
    value of another type than the service's own is passed over.
    ``connector_albums`` is global: the rows are locked in the order that every
    batch takes them. ``:connector_track_ids`` keeps the statement to the albums
    of those songs, and NULL is all of them.
    """
    return """
        WITH facts AS (
            SELECT ca.id, stated.format, stated.release_date, images.covers
            FROM connector_albums ca
            CROSS JOIN LATERAL (
                SELECT CASE WHEN jsonb_typeof(ca.raw_metadata->'album_type') = 'string'
                            THEN NULLIF(lower(ca.raw_metadata->>'album_type'), '')
                       END AS format,
                       CASE WHEN jsonb_typeof(ca.raw_metadata->'release_date') = 'string'
                            THEN NULLIF(ca.raw_metadata->>'release_date', '')
                       END AS release_date
            ) AS stated
            CROSS JOIN LATERAL (
                SELECT jsonb_agg(
                           jsonb_build_object(
                               'url', image.item->'url',
                               'width',
                               CASE WHEN jsonb_typeof(image.item->'width') = 'number'
                                    THEN image.item->'width' END
                           ) ORDER BY image.place
                       ) AS covers
                FROM jsonb_array_elements(
                         CASE WHEN jsonb_typeof(ca.raw_metadata->'images') = 'array'
                              THEN ca.raw_metadata->'images' ELSE '[]'::jsonb END
                     ) WITH ORDINALITY AS image(item, place)
                WHERE jsonb_typeof(image.item->'url') = 'string'
                  AND image.item->>'url' <> ''
            ) AS images
            WHERE (CAST(:connector_track_ids AS uuid[]) IS NULL
                   OR ca.id IN (SELECT connector_album_id FROM connector_tracks
                                WHERE id = ANY(:connector_track_ids)))
              AND (ca.format IS NULL AND stated.format IS NOT NULL
                   OR ca.release_date IS NULL AND stated.release_date IS NOT NULL
                   OR ca.covers IS NULL AND images.covers IS NOT NULL)
            ORDER BY ca.connector_name, ca.connector_album_identifier COLLATE "C"
            FOR UPDATE OF ca
        )
        UPDATE connector_albums ca
        SET format = COALESCE(ca.format, facts.format),
            release_date = COALESCE(ca.release_date, facts.release_date),
            covers = COALESCE(ca.covers, facts.covers)
        FROM facts
        WHERE ca.id = facts.id
    """


def backfill_albums_sql() -> str:
    r"""Mint ``albums``, credit and map them, and place the tracks on them.

    One service album id is one album. A track whose live primary mapping names
    a connector album goes on that album. Its title is the service's without
    its edition, by the SQL twin of
    ``domain.matching.album_resolution.strip_edition_qualifiers``, which
    ``tests/integration/repositories/test_album_backfill.py`` pins to it. Its
    credit is the primary artist of more than half of the user's tracks on it.
    Without such a majority, or with a Various Artists one, the album
    ``is_various`` and has no credit. The sentinel list is
    ``VARIOUS_ARTISTS_SENTINELS``.

    Nothing joins by name. The stored payloads do not say what is an album and
    what is a single, so two editions are two albums until album enrichment
    learns enough to join them. A track that only names an album gets none: an
    import places it once an album is known to have the name.

    Which album a track gets, first match wins: the one its connector album is
    mapped to; the one most of the connector album's placed tracks are on, then
    the oldest of those; a new one. The id of a new one is a hash of the
    service's id, so a re-run finds it. The release date is left NULL, because a
    track's date is its edition's.

    Each connector album gets one mapping, priced as the import prices a
    service id ("direct"). The edition with the most tracks is primary. Only a
    NULL ``tracks.album_id`` is filled.
    """
    return r"""
        WITH pattern AS (
            -- An edition word, between words that may stand beside one.
            SELECT '((' || beside || ')' || gap || ')*(' || edition || ')('
                   || gap || '((' || edition || ')|(' || beside || ')))*' AS qualifier
            FROM (
                SELECT 're-?master(s|ed|ing)?|deluxe|expanded|anniversary|bonus|'
                       're-?issued?|mono|stereo|(special|limited|legacy|'
                       'definitive|collector\W?s)\s+editions?' AS edition,
                       '\d+(st|nd|rd|th)?|the|and|with|original|super|special|'
                       'limited|legacy|definitive|collector\W?s|editions?|'
                       'versions?|album|recordings?|digital(ly)?|newly|tracks?|'
                       'mix|master' AS beside,
                       '[\s,/&+:-]+' AS gap
            ) AS words
        ),
        linked AS MATERIALIZED (
            SELECT DISTINCT ON (t.id)
                   t.id AS track_id, t.user_id, t.album_id,
                   ca.id AS connector_album_id, ca.connector_name,
                   ca.connector_album_identifier,
                   ta.artist_id, ta.credited_name,
                   COALESCE(
                       NULLIF(t.artist_normalized, ''), lower(ta.credited_name)
                   ) AS artist_key
            FROM tracks t
            JOIN track_artists ta ON ta.track_id = t.id AND ta.position = 0
            JOIN track_mappings m
              ON m.track_id = t.id AND m.user_id = t.user_id
             AND m.is_primary AND m.superseded_at IS NULL
             -- A match stores one of the releases a recording is on.
             AND m.connector_name <> 'musicbrainz'
            JOIN connector_tracks ct ON ct.id = m.connector_track_id
            JOIN connector_albums ca ON ca.id = ct.connector_album_id
            ORDER BY t.id, m.confidence DESC, m.id
        ),
        titled AS MATERIALIZED (
            SELECT ca.id AS connector_album_id, COALESCE(
                       NULLIF(
                           btrim(
                               regexp_replace(
                                   regexp_replace(
                                       spaced.title,
                                       '\s*[(\[]\s*' || pattern.qualifier
                                           || '\s*[)\]]',
                                       '', 'gi'
                                   ),
                                   '\s+[-\u2013\u2014]\s*' || pattern.qualifier
                                       || '\s*$',
                                   '', 'i'
                               )
                           ),
                           ''
                       ),
                       spaced.title
                   ) AS title
            FROM connector_albums ca
            CROSS JOIN pattern
            CROSS JOIN LATERAL (
                -- Every character Python's ``str.split`` calls whitespace: which
                -- of them ``\s`` matches depends on the database's locale.
                SELECT btrim(regexp_replace(
                    ca.title,
                    '[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a'
                    '\u2028\u2029\u202f\u205f\u3000]+',
                    ' ', 'g'
                )) AS title
            ) AS spaced
            WHERE spaced.title <> ''
              AND ca.id IN (SELECT connector_album_id FROM linked)
        ),
        counted AS (
            SELECT linked.*, titled.title,
                   count(*) OVER (
                       PARTITION BY user_id, connector_album_id, artist_key
                   ) AS by_artist,
                   count(*) OVER (
                       PARTITION BY user_id, connector_album_id
                   ) AS edition_size
            FROM linked JOIN titled USING (connector_album_id)
        ),
        credited AS (
            SELECT counted.*,
                   max(artist_key) FILTER (WHERE by_artist * 2 > edition_size) OVER (
                       PARTITION BY user_id, connector_album_id
                   ) AS credit_key
            FROM counted
        ),
        owners AS (
            SELECT DISTINCT ON (linked.user_id, linked.connector_album_id)
                   linked.user_id, linked.connector_album_id, linked.album_id
            FROM linked
            JOIN albums a ON a.id = linked.album_id
            GROUP BY linked.user_id, linked.connector_album_id, linked.album_id,
                     a.created_at
            ORDER BY linked.user_id, linked.connector_album_id, count(*) DESC,
                     a.created_at, linked.album_id
        ),
        placed AS MATERIALIZED (
            SELECT c.track_id, c.user_id, c.connector_album_id, c.connector_name,
                   c.edition_size, c.artist_id, c.credited_name, c.title,
                   c.artist_key = c.credit_key AS holds_credit,
                   c.album_id IS NULL AS unplaced,
                   am.id IS NULL AS unmapped,
                   c.credit_key IS NULL OR c.credit_key IN (
                       'various artists', 'various', 'va', 'v/a', 'v.a.',
                       'verschiedene interpreten'
                   ) AS is_various,
                   COALESCE(
                       am.album_id,
                       owners.album_id,
                       md5(jsonb_build_array(
                           c.user_id, c.connector_name, c.connector_album_identifier
                       )::text)::uuid
                   ) AS album_id
            FROM credited c
            LEFT JOIN album_mappings am
              ON am.user_id = c.user_id
             AND am.connector_album_id = c.connector_album_id
            LEFT JOIN owners
              ON owners.user_id = c.user_id
             AND owners.connector_album_id = c.connector_album_id
        ),
        minted AS (
            INSERT INTO albums (
                id, user_id, title, is_various, secondary_types,
                created_at, updated_at
            )
            SELECT DISTINCT ON (album_id)
                   album_id, user_id, title, is_various, ARRAY[]::text[],
                   now(), now()
            FROM placed
            WHERE unplaced
            ORDER BY album_id
            ON CONFLICT (id) DO NOTHING
            RETURNING id
        ),
        credits AS (
            INSERT INTO album_artists (
                id, user_id, album_id, artist_id, position, credited_name,
                created_at, updated_at
            )
            SELECT DISTINCT ON (placed.album_id)
                   gen_random_uuid(), placed.user_id, placed.album_id,
                   placed.artist_id, 0, placed.credited_name, now(), now()
            FROM placed
            JOIN minted ON minted.id = placed.album_id
            WHERE placed.holds_credit AND NOT placed.is_various
            ORDER BY placed.album_id, (placed.artist_id IS NULL),
                     placed.credited_name
        ),
        mapped AS (
            INSERT INTO album_mappings (
                id, user_id, album_id, connector_album_id, connector_name,
                match_method, confidence, origin, is_primary,
                created_at, updated_at
            )
            SELECT gen_random_uuid(), e.user_id, e.album_id, e.connector_album_id,
                   e.connector_name, 'direct', 100, 'automatic',
                   row_number() OVER (
                       PARTITION BY e.user_id, e.album_id, e.connector_name
                       ORDER BY e.edition_size DESC, e.connector_album_id
                   ) = 1 AND NOT EXISTS (
                       SELECT 1 FROM album_mappings held
                       WHERE held.user_id = e.user_id
                         AND held.album_id = e.album_id
                         AND held.connector_name = e.connector_name
                         AND held.is_primary
                   ),
                   now(), now()
            FROM (
                SELECT DISTINCT user_id, album_id, connector_album_id,
                       connector_name, edition_size
                FROM placed
                WHERE unmapped
            ) AS e
            ON CONFLICT (user_id, connector_album_id) DO NOTHING
        )
        UPDATE tracks
        SET album_id = placed.album_id
        FROM placed
        WHERE tracks.id = placed.track_id AND placed.unplaced
    """
