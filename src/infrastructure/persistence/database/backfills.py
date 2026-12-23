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
    not visit a track the library already has. The enrichment run fills them.

    ``ON CONFLICT DO NOTHING`` on the identity key: a record the import
    already wrote keeps its own payload, and re-running converges.

    ``:connector_track_ids`` keeps the statement to some rows, for the
    enrichment run, and NULL is all of them.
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
    filled. No stored payload has a disc or track number; the enrichment run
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


def backfill_albums_sql() -> str:
    r"""Mint ``albums``, credit and map them, and place the tracks on them.

    One service album id is always one album. A track whose live primary
    mapping names a connector album takes that album's title and credit; any
    other track uses its own album title and primary credit. The credit of a
    connector album is the primary artist of more than half of the user's
    tracks on it. Without such a majority, or with a Various Artists one, the
    album ``is_various`` and has no credit. The sentinel list is
    ``VARIOUS_ARTISTS_SENTINELS``.

    Which album a track gets, first match wins:

    1. The album its connector album is mapped to.
    2. The album most of the connector album's placed tracks are on, then the
       oldest of those.
    3. The album its name names: the title without its edition, and the credit.
       ``joins`` says whether a connector album may join others by name, and is
       the SQL twin of ``domain.matching.album_resolution.joins_by_name``. The
       nested ``regexp_replace`` is that of ``strip_edition_qualifiers``.
       ``tests/integration/repositories/test_album_backfill.py`` and
       ``tests/integration/services/test_album_joins.py`` pin the twins to
       each other.
    4. For a connector album that may not join, its own.

    A track with only a name gets no album when a connector album that has the
    name may not join by it: which of them it means is not known.

    A new album's id is a hash of 3 or 4, so a re-run finds the album the
    first run made. ``title`` is the shortest stripped title of its editions;
    each edition's own title stays on ``connector_albums``. The release date
    is left NULL, because a track's date is its edition's.

    Each connector album gets one mapping, priced as the import prices a
    service id ("direct"). The edition with the most tracks is primary.

    Only a NULL ``tracks.album_id`` is filled. A track with no album title or
    no credit stays without an album.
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
            SELECT t.id AS track_id, t.user_id, t.album_id,
                   edition.connector_album_id, edition.connector_name,
                   edition.connector_album_identifier, edition.format,
                   named.title AS stated_title, lower(t.title) AS track_title,
                   ta.artist_id, ta.credited_name,
                   COALESCE(
                       NULLIF(t.artist_normalized, ''), lower(ta.credited_name)
                   ) AS artist_key
            FROM tracks t
            JOIN track_artists ta ON ta.track_id = t.id AND ta.position = 0
            LEFT JOIN (
                SELECT DISTINCT ON (m.track_id)
                       m.track_id, m.user_id, ca.id AS connector_album_id,
                       ca.connector_name, ca.connector_album_identifier, ca.title,
                       lower(NULLIF(ca.raw_metadata->>'album_type', '')) AS format
                FROM track_mappings m
                JOIN connector_tracks ct ON ct.id = m.connector_track_id
                JOIN connector_albums ca ON ca.id = ct.connector_album_id
                WHERE m.is_primary AND m.superseded_at IS NULL
                  -- A match stores one of the releases a recording is on.
                  AND m.connector_name <> 'musicbrainz'
                ORDER BY m.track_id, m.confidence DESC, m.id
            ) AS edition
              ON edition.track_id = t.id AND edition.user_id = t.user_id
            CROSS JOIN LATERAL (
                -- Every character Python's ``str.split`` calls whitespace: which
                -- of them ``\s`` matches depends on the database's locale.
                SELECT btrim(regexp_replace(
                    COALESCE(edition.title, t.album),
                    '[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a'
                    '\u2028\u2029\u202f\u205f\u3000]+',
                    ' ', 'g'
                )) AS title
            ) AS named
            WHERE named.title <> ''
        ),
        stripped AS MATERIALIZED (
            SELECT stated.title AS stated_title, COALESCE(
                       NULLIF(
                           btrim(
                               regexp_replace(
                                   regexp_replace(
                                       stated.title,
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
                       stated.title
                   ) AS title
            FROM (SELECT DISTINCT stated_title AS title FROM linked) AS stated
            CROSS JOIN pattern
        ),
        counted AS (
            SELECT linked.*, stripped.title, lower(stripped.title) AS name,
                   count(*) OVER (
                       PARTITION BY user_id, connector_album_id, artist_key
                   ) AS by_artist,
                   count(*) OVER (
                       PARTITION BY user_id, connector_album_id
                   ) AS edition_size,
                   bool_and(starts_with(track_title, lower(stripped.title))) OVER (
                       PARTITION BY user_id, connector_album_id
                   ) AS only_title_track
            FROM linked JOIN stripped USING (stated_title)
        ),
        credited AS (
            SELECT counted.*,
                   CASE WHEN connector_album_id IS NULL THEN artist_key
                        ELSE max(artist_key) FILTER (
                            WHERE by_artist * 2 > edition_size
                        ) OVER (PARTITION BY user_id, connector_album_id)
                   END AS credit_key
            FROM counted
        ),
        judged AS (
            SELECT credited.*, v.is_various,
                   CASE WHEN connector_album_id IS NOT NULL THEN
                       NOT v.is_various
                       AND name <> credit_key
                       -- Named after its artist, as the service spells the name.
                       AND NOT bool_or(
                           artist_key = credit_key AND name = lower(credited_name)
                       ) OVER (PARTITION BY user_id, connector_album_id)
                       AND title !~* (
                           '\y(greatest|best of|hits|anthology|collections?|'
                           'essentials?|singles|gold)\y'
                           '|^(live|(mtv )?unplugged|acoustic|demos?|'
                           'remix(es|ed)?|instrumentals?|untitled|b-sides|'
                           'sessions?)$'
                       )
                       AND COALESCE(format, 'album') = 'album'
                       AND (format IS NOT NULL OR NOT only_title_track)
                   END AS joins
            FROM credited
            CROSS JOIN LATERAL (
                SELECT credit_key IS NULL OR credit_key IN (
                    'various artists', 'various', 'va', 'v/a', 'v.a.',
                    'verschiedene interpreten'
                ) AS is_various
            ) AS v
        ),
        owners AS (
            SELECT DISTINCT ON (linked.user_id, linked.connector_album_id)
                   linked.user_id, linked.connector_album_id, linked.album_id
            FROM linked
            JOIN albums a ON a.id = linked.album_id
            WHERE linked.connector_album_id IS NOT NULL
            GROUP BY linked.user_id, linked.connector_album_id, linked.album_id,
                     a.created_at
            ORDER BY linked.user_id, linked.connector_album_id, count(*) DESC,
                     a.created_at, linked.album_id
        ),
        placed AS MATERIALIZED (
            SELECT j.track_id, j.user_id, j.connector_album_id, j.connector_name,
                   j.edition_size, j.artist_id, j.credited_name, j.title,
                   j.is_various,
                   j.artist_key = j.credit_key AS holds_credit,
                   j.album_id IS NULL AND NOT (
                       j.connector_album_id IS NULL
                       AND COALESCE(bool_or(NOT j.joins) OVER (
                           PARTITION BY j.user_id, j.name, j.credit_key
                       ), FALSE)
                   ) AS unplaced,
                   am.id IS NULL AS unmapped,
                   COALESCE(
                       am.album_id,
                       owners.album_id,
                       md5(CASE
                           WHEN j.joins IS FALSE THEN jsonb_build_array(
                               j.user_id, 'edition', j.connector_name,
                               j.connector_album_identifier
                           )
                           ELSE jsonb_build_array(j.user_id, j.name, j.credit_key)
                       END::text)::uuid
                   ) AS album_id
            FROM judged j
            LEFT JOIN album_mappings am
              ON am.user_id = j.user_id
             AND am.connector_album_id = j.connector_album_id
            LEFT JOIN owners
              ON owners.user_id = j.user_id
             AND owners.connector_album_id = j.connector_album_id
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
            ORDER BY album_id, length(title), title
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
                WHERE unmapped AND connector_album_id IS NOT NULL
            ) AS e
            ON CONFLICT (user_id, connector_album_id) DO NOTHING
        )
        UPDATE tracks
        SET album_id = placed.album_id
        FROM placed
        WHERE tracks.id = placed.track_id AND placed.unplaced
    """
