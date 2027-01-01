"""One rating per song: likes become ratings, and mixd's own like ends.

A song that is liked in mixd, on Spotify or on Apple Music becomes at least ``yah``,
with the date of its earliest like and an event. A ``nah`` that the user gave by hand
stays, because many likes carry the date of their import and can't say which came first.
The ``mixd`` likes go: the ratings say the same. The likes on record for a service stay,
and none is marked to be taken back there.

mixd starts to send likes to Spotify with this release. A like that the user took back
there was deleted from its record until now, and only its ``mixd`` like is left. It goes
on record again, so that no export likes the song there against the user's will. Only a
song that one import from Apple Music brought is known to have had no like there.

From this release on, a like without a date is one that waits for an import to date it,
and can be taken back then. So a stored one that has none gets the date of its row.

``track_likes.removal_asked_at`` marks a like that the next export takes back,
``rating_before`` is the rating that the song had before that, and ``taken_back_at``
marks a like that an export took back. The stored ratings can be ``skip``.

Saved workflows, and their versions, that started from the liked songs start from
``yah`` and ``star``. A choice of one service is dropped, because a rating has none.
Those that started from one rating keep their order, last played first. The definitions
that a run stored stay as they ran.

The downgrade makes ``mixd`` likes from ``yah`` and ``star``. It can't restore the
earlier ratings, and ``skip`` becomes ``nah``, which that release doesn't tell apart.
It also forgets which likes were taken back or wait for it, so a later upgrade can rate
such a song ``yah`` again.

Revision ID: 079_one_rating
Revises: 078_album_facts
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "079_one_rating"
down_revision: str | None = "078_album_facts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RATE_LIKED_SONGS = """
    WITH liked AS (
        SELECT user_id, track_id, min(COALESCE(liked_at, created_at)) AS liked_at
        FROM track_likes
        WHERE service IN ('mixd', 'spotify', 'apple')
        GROUP BY user_id, track_id
    ),
    raised AS (
        SELECT liked.*, rated.state AS old_state
        FROM liked
        LEFT JOIN track_preferences rated
          ON rated.user_id = liked.user_id AND rated.track_id = liked.track_id
        WHERE rated.state IS NULL
           OR rated.state = 'hmm'
           OR (rated.state = 'nah' AND rated.source <> 'manual')
    ),
    events AS (
        INSERT INTO track_preference_events (
            id, user_id, track_id, old_state, new_state, source, preferred_at,
            created_at, updated_at
        )
        SELECT gen_random_uuid(), user_id, track_id, old_state, 'yah',
               'service_import', liked_at, now(), now()
        FROM raised
    )
    INSERT INTO track_preferences (
        id, user_id, track_id, state, source, preferred_at, created_at, updated_at
    )
    SELECT gen_random_uuid(), user_id, track_id, 'yah', 'service_import', liked_at,
           now(), now()
    FROM raised
    ON CONFLICT (user_id, track_id) DO UPDATE
    SET state = EXCLUDED.state, source = EXCLUDED.source,
        preferred_at = EXCLUDED.preferred_at, updated_at = EXCLUDED.updated_at
"""

# Every import stored the ``mixd`` like beside the one of its service, both with one
# ``created_at``. So an ``apple`` like with another one was sent there by mixd, or came
# when the song was liked already. The likes that a downgrade makes tell of no service,
# and it gives them equal dates.
_REMEMBER_TAKEN_BACK = """
    INSERT INTO track_likes (
        id, user_id, track_id, service, liked_at, created_at, updated_at
    )
    SELECT gen_random_uuid(), here.user_id, here.track_id, 'spotify', here.liked_at,
           now(), now()
    FROM track_likes here
    WHERE here.service = 'mixd'
      AND here.liked_at IS DISTINCT FROM here.created_at
      AND NOT EXISTS (
          SELECT FROM track_likes there
          WHERE there.user_id = here.user_id AND there.track_id = here.track_id
            AND (
                there.service = 'spotify'
                OR (there.service = 'apple' AND there.created_at = here.created_at)
            )
      )
"""

_LIKE_RATED_SONGS = """
    INSERT INTO track_likes (
        id, user_id, track_id, service, liked_at, created_at, updated_at
    )
    SELECT gen_random_uuid(), user_id, track_id, 'mixd', preferred_at,
           preferred_at, now()
    FROM track_preferences
    WHERE state IN ('yah', 'star')
    ON CONFLICT (user_id, track_id, service) DO NOTHING
"""

# Each gives the new ``task`` of a definition. ``config`` is its config, or ``{}``.
_START_FROM_RATINGS = """
    CASE task ->> 'type'
    WHEN 'source.liked_tracks' THEN task || jsonb_build_object(
        'type', 'source.preferred_tracks',
        'config', config - 'connector_filter' - 'sort_by'
            || '{"states": ["yah", "star"]}'
            || CASE config ->> 'sort_by'
               WHEN 'liked_at_desc' THEN '{"sort_by": "rated_at_desc"}'::jsonb
               WHEN 'liked_at_asc' THEN '{"sort_by": "rated_at_asc"}'
               WHEN 'title_asc' THEN '{"sort_by": "title_asc"}'
               WHEN 'random' THEN '{"sort_by": "random"}'
               ELSE '{}'
               END
    )
    WHEN 'source.preferred_tracks' THEN task || jsonb_build_object(
        'config', '{"sort_by": "played_at_desc"}' || config - 'state'
            || CASE jsonb_typeof(config -> 'state')
               WHEN 'string' THEN
                   jsonb_build_object('states', jsonb_build_array(config -> 'state'))
               ELSE '{}'
               END
    )
    ELSE task
    END
"""

# The earlier node takes one rating. Several are the liked songs, as near as it gets.
_START_FROM_LIKES = """
    CASE
    WHEN task ->> 'type' <> 'source.preferred_tracks' THEN task
    WHEN jsonb_array_length(states) = 1 THEN task || jsonb_build_object(
        'config', config - 'states' - 'sort_by' || jsonb_build_object(
            'state', CASE states ->> 0 WHEN 'skip' THEN 'nah' ELSE states ->> 0 END
        )
    )
    ELSE task || jsonb_build_object(
        'type', 'source.liked_tracks',
        'config', config - 'states' - 'sort_by'
            || CASE config ->> 'sort_by'
               WHEN 'rated_at_desc' THEN '{"sort_by": "liked_at_desc"}'::jsonb
               WHEN 'rated_at_asc' THEN '{"sort_by": "liked_at_asc"}'
               WHEN 'title_asc' THEN '{"sort_by": "title_asc"}'
               WHEN 'random' THEN '{"sort_by": "random"}'
               ELSE '{}'
               END
    )
    END
"""


def _rewrite_definitions(new_task: str) -> None:
    for table in ("workflows", "workflow_versions"):
        op.execute(
            sa.text(f"""
                UPDATE {table} SET definition = jsonb_set(definition, '{{tasks}}', (
                    SELECT jsonb_agg({new_task} ORDER BY place)
                    FROM jsonb_array_elements(definition -> 'tasks')
                        WITH ORDINALITY AS listed (task, place),
                    LATERAL (SELECT CASE jsonb_typeof(task -> 'config')
                        WHEN 'object' THEN task -> 'config' ELSE '{{}}' END
                    ) AS has_config (config),
                    LATERAL (SELECT CASE jsonb_typeof(config -> 'states')
                        WHEN 'array' THEN config -> 'states' ELSE '[]' END
                    ) AS has_states (states)
                ))
                WHERE definition @> '{{"tasks": [{{"type": "source.liked_tracks"}}]}}'
                   OR definition @> '{{"tasks": [{{"type": "source.preferred_tracks"}}]}}'
            """)
        )


def _prepare() -> None:
    # An import holds the rows that it wrote until it commits, and every reader
    # would wait behind this one.
    op.execute(sa.text("SET LOCAL lock_timeout = '30s'"))
    # Every tenant's rows. ``row_security = off`` makes a policy an error where it
    # would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))


def _allow_ratings(*states: str) -> None:
    name = op.f("ck_track_preferences_valid_state")
    op.drop_constraint(name, "track_preferences", type_="check")
    listed = ", ".join(f"'{state}'" for state in states)
    op.create_check_constraint(
        name, "track_preferences", sa.text(f"state IN ({listed})")
    )


def upgrade() -> None:
    _prepare()
    for column in ("removal_asked_at", "taken_back_at"):
        op.add_column(
            "track_likes",
            sa.Column(column, sa.DateTime(timezone=True), nullable=True),
        )
    op.add_column("track_likes", sa.Column("rating_before", sa.String(16)))
    _allow_ratings("hmm", "nah", "skip", "yah", "star")
    op.execute(sa.text(_RATE_LIKED_SONGS))
    op.execute(sa.text(_REMEMBER_TAKEN_BACK))
    op.execute(sa.text("DELETE FROM track_likes WHERE service = 'mixd'"))
    op.execute(
        sa.text("UPDATE track_likes SET liked_at = created_at WHERE liked_at IS NULL")
    )
    _rewrite_definitions(_START_FROM_RATINGS)


def downgrade() -> None:
    """Go back to likes. The ratings from before the upgrade are gone."""
    _prepare()
    _rewrite_definitions(_START_FROM_LIKES)
    # The earlier release knows a like only by its row.
    op.execute(sa.text("DELETE FROM track_likes WHERE taken_back_at IS NOT NULL"))
    op.execute(sa.text(_LIKE_RATED_SONGS))
    for table, column in (
        ("track_preferences", "state"),
        ("track_preference_events", "old_state"),
        ("track_preference_events", "new_state"),
    ):
        op.execute(
            sa.text(f"UPDATE {table} SET {column} = 'nah' WHERE {column} = 'skip'")
        )
    _allow_ratings("hmm", "nah", "yah", "star")
    # A playlist can have both, and the earlier release keeps each rule once.
    op.execute(
        sa.text(
            "DELETE FROM playlist_assignments skip USING playlist_assignments nah"
            " WHERE skip.action_type = 'set_preference' AND skip.action_value = 'skip'"
            " AND nah.action_type = 'set_preference' AND nah.action_value = 'nah'"
            " AND nah.user_id = skip.user_id"
            " AND nah.connector_playlist_id = skip.connector_playlist_id"
        )
    )
    op.execute(
        sa.text(
            "UPDATE playlist_assignments SET action_value = 'nah'"
            " WHERE action_type = 'set_preference' AND action_value = 'skip'"
        )
    )
    for column in ("taken_back_at", "rating_before", "removal_asked_at"):
        op.drop_column("track_likes", column)
