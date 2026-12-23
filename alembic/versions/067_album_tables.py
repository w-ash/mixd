"""Albums become first-class: canonical rows, connector records, credits, mappings.

Five tables on the artist precedent (060). ``albums`` is the per-user
canonical; ``connector_albums`` is the global service-record cache with no
``user_id`` and no RLS, like ``connector_artists``; ``album_mappings`` joins
them per user; ``album_artists`` holds the canonical album credits and
``connector_album_artists`` is its global twin.

Two existing tables gain the album columns:

* ``tracks.album_id`` is the membership decision.
* ``connector_tracks.connector_album_id``, ``disc_number`` and
  ``track_number`` are edition facts: a track's position differs between two
  editions of one album, so the position stays with the service's own record.

The rules 060 states hold here too. External identifiers are references, never
keys, so ``release_group_mbid``, ``barcode`` and ``title`` carry no unique
constraint. ``album_mappings`` has no supersession columns.

The vocabularies are inlined rather than imported from the domain: a migration
is a frozen record of the schema at this revision.
``tests/unit/migrations/test_067_album_tables.py`` asserts they still equal the
domain sets.

``ix_albums_title_trgm`` is migration-only and absent from the ORM, because it
needs the pg_trgm extension. It is listed in ``_MIGRATION_ONLY_INDEXES`` in the
schema gate.

A statement here can wait for an import that is running, and every reader of
``tracks`` then waits behind it. ``lock_timeout`` ends that after a few seconds:
the migration fails, changes nothing, and can be run again.

Plain DDL, no ``CONCURRENTLY``: the release command runs over the Neon pooler
URL, where ``autocommit_block`` cannot run (see 049 and 051).

Revision ID: 067_album_tables
Revises: 066_user_connector_playlists
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "067_album_tables"
down_revision: str | None = "066_user_connector_playlists"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Sorted, so the rendered DDL matches the ORM's constraint text exactly.
ALBUM_TYPES: tuple[str, ...] = ("album", "ep", "other", "single")

MATCH_METHODS: tuple[str, ...] = (
    "artist_title",
    "canonical_reuse",
    "direct",
    "direct_import",
    "direct_import_stale_id",
    "isrc",
    "isrc_match",
    "isrc_match_stale_id",
    "isrc_suspect",
    "lastfm_discovery",
    "lastfm_import",
    "lastfm_import_raw_alias",
    "mb_url_rel",
    "mbid",
    "mbid_match",
    "search_fallback",
    "search_fallback_stale_id",
    "spotify_connector_play_resolver",
    "spotify_redirect",
)

MAPPING_ORIGINS: tuple[str, ...] = ("automatic", "manual_override")

# Tables carrying a ``user_id`` of their own. The two connector tables are
# global service facts and stay outside RLS.
_RLS_TABLES: tuple[str, ...] = ("albums", "album_mappings", "album_artists")


def _in_list(column_name: str, vocabulary: tuple[str, ...]) -> str:
    members = ", ".join(f"'{value}'" for value in vocabulary)
    return f"{column_name} IN ({members})"


def _enable_rls(table: str) -> None:
    op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            f"CREATE POLICY user_isolation ON {table} FOR ALL "
            f"USING (user_id = current_setting('app.user_id', TRUE))"
        )
    )


def _timestamps() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def _create_albums() -> None:
    op.create_table(
        "albums",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        # No server default: an INSERT that omits the tenant must fail with
        # NotNullViolation rather than land in a phantom tenant (055).
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("is_various", sa.Boolean(), nullable=False),
        sa.Column("album_type", sa.String(16), nullable=True),
        sa.Column("secondary_types", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("release_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_group_mbid", sa.String(64), nullable=True),
        sa.Column("enriched_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_albums")),
        sa.CheckConstraint(
            _in_list("album_type", ALBUM_TYPES),
            name=op.f("ck_albums_album_type_vocabulary"),
        ),
    )
    op.create_index("ix_albums_user_title", "albums", ["user_id", "title"])
    op.create_index("ix_albums_user_enriched_at", "albums", ["user_id", "enriched_at"])
    op.create_index("ix_albums_release_group_mbid", "albums", ["release_group_mbid"])
    op.execute(sa.text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    op.execute(
        sa.text(
            "CREATE INDEX ix_albums_title_trgm ON albums USING gin (title gin_trgm_ops)"
        )
    )
    _enable_rls("albums")


def _create_connector_albums() -> None:
    op.create_table(
        "connector_albums",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connector_name", sa.String(32), nullable=False),
        sa.Column("connector_album_identifier", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("family_identifier", sa.String(), nullable=True),
        sa.Column("barcode", sa.String(), nullable=True),
        sa.Column("raw_metadata", postgresql.JSONB(), nullable=False),
        sa.Column("last_updated", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_connector_albums")),
        sa.UniqueConstraint(
            "connector_name",
            "connector_album_identifier",
            name="uq_connector_albums_identity",
        ),
    )
    op.create_index("ix_connector_albums_barcode", "connector_albums", ["barcode"])


def _create_album_mappings() -> None:
    op.create_table(
        "album_mappings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("album_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connector_album_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connector_name", sa.String(32), nullable=False),
        sa.Column("match_method", sa.String(32), nullable=False),
        sa.Column("confidence", sa.Integer(), nullable=False),
        sa.Column("confidence_evidence", postgresql.JSONB(), nullable=True),
        sa.Column("origin", sa.String(20), server_default="automatic", nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_album_mappings")),
        # CASCADE: these rows are current identity, not history.
        sa.ForeignKeyConstraint(
            ["album_id"],
            ["albums.id"],
            name=op.f("fk_album_mappings_album_id_albums"),
            ondelete="CASCADE",
        ),
        # RESTRICT: the connector row is a shared cache entry other tenants'
        # mappings may name.
        sa.ForeignKeyConstraint(
            ["connector_album_id"],
            ["connector_albums.id"],
            name=op.f("fk_album_mappings_connector_album_id_connector_albums"),
            ondelete="RESTRICT",
        ),
        # The live key the generic mapping repository conflicts on.
        sa.UniqueConstraint(
            "user_id", "connector_album_id", name="uq_album_mappings_user_connector"
        ),
        sa.CheckConstraint(
            _in_list("match_method", MATCH_METHODS),
            name=op.f("ck_album_mappings_match_method_vocabulary"),
        ),
        sa.CheckConstraint(
            _in_list("origin", MAPPING_ORIGINS),
            name=op.f("ck_album_mappings_origin_vocabulary"),
        ),
    )
    op.create_index(
        "uq_album_mappings_primary",
        "album_mappings",
        ["user_id", "album_id", "connector_name"],
        unique=True,
        postgresql_where=sa.text("is_primary = TRUE"),
    )
    op.create_index(
        "ix_album_mappings_album_lookup", "album_mappings", ["user_id", "album_id"]
    )
    _enable_rls("album_mappings")


def _credit_columns() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("credited_name", sa.String(), nullable=False),
        sa.Column("join_phrase", sa.String(), nullable=True),
        sa.Column("role", sa.String(), nullable=True),
        *_timestamps(),
    )


def _create_album_artists() -> None:
    op.create_table(
        "album_artists",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("album_id", postgresql.UUID(as_uuid=True), nullable=False),
        # Nullable and SET NULL: a credit survives without its artist row.
        sa.Column("artist_id", postgresql.UUID(as_uuid=True), nullable=True),
        *_credit_columns(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_album_artists")),
        sa.ForeignKeyConstraint(
            ["album_id"],
            ["albums.id"],
            name=op.f("fk_album_artists_album_id_albums"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["artist_id"],
            ["artists.id"],
            name=op.f("fk_album_artists_artist_id_artists"),
            ondelete="SET NULL",
        ),
        # Also the writer's and the backfill's ON CONFLICT arbiter.
        sa.UniqueConstraint(
            "album_id", "position", name="uq_album_artists_album_position"
        ),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_album_artists_position_nonneg")
        ),
    )
    # The SET NULL FK needs its own index for the delete-time probe.
    op.create_index("ix_album_artists_artist", "album_artists", ["artist_id"])
    op.create_index(
        "ix_album_artists_user_artist", "album_artists", ["user_id", "artist_id"]
    )
    _enable_rls("album_artists")


def _create_connector_album_artists() -> None:
    op.create_table(
        "connector_album_artists",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connector_album_id", postgresql.UUID(as_uuid=True), nullable=False),
        # Nullable and SET NULL: a credit whose service gave no artist id has
        # no record to point at and keeps its name.
        sa.Column("connector_artist_id", postgresql.UUID(as_uuid=True), nullable=True),
        *_credit_columns(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_connector_album_artists")),
        sa.ForeignKeyConstraint(
            ["connector_album_id"],
            ["connector_albums.id"],
            name=op.f("fk_connector_album_artists_connector_album_id_connector_albums"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["connector_artist_id"],
            ["connector_artists.id"],
            # Named by hand: the convention's name is over the 63-character limit.
            name="fk_connector_album_artists_connector_artist",
            ondelete="SET NULL",
        ),
        # Also the writer's ON CONFLICT arbiter.
        sa.UniqueConstraint(
            "connector_album_id",
            "position",
            name="uq_connector_album_artists_album_position",
        ),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_connector_album_artists_position_nonneg")
        ),
    )
    op.create_index(
        "ix_connector_album_artists_artist",
        "connector_album_artists",
        ["connector_artist_id"],
    )


def _add_track_columns() -> None:
    op.add_column(
        "connector_tracks",
        sa.Column("connector_album_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "connector_tracks", sa.Column("disc_number", sa.Integer(), nullable=True)
    )
    op.add_column(
        "connector_tracks", sa.Column("track_number", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(
        op.f("fk_connector_tracks_connector_album_id_connector_albums"),
        "connector_tracks",
        "connector_albums",
        ["connector_album_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_connector_tracks_album_order",
        "connector_tracks",
        ["connector_album_id", "disc_number", "track_number"],
    )

    op.add_column(
        "tracks", sa.Column("album_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    # RESTRICT, as the keys to ``tracks`` since 065: a session that a policy
    # filters cannot see another user's track, and SET NULL would clear its link.
    op.create_foreign_key(
        op.f("fk_tracks_album_id_albums"),
        "tracks",
        "albums",
        ["album_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_tracks_user_album", "tracks", ["user_id", "album_id"])


def _take_turns_with_imports() -> None:
    """Lock the two tables that change, or give up on an import that holds them.

    Before anything else, and in the order that an import writes them: a foreign
    key to ``artists`` locks that table too, and an import can hold it. A read
    waits behind this statement, and the timeout is what bounds that wait.
    Nothing is kept, so run it again.
    """
    op.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    op.execute(sa.text("LOCK TABLE connector_tracks, tracks IN ACCESS EXCLUSIVE MODE"))


def upgrade() -> None:
    _take_turns_with_imports()
    _create_albums()
    _create_connector_albums()
    _create_album_mappings()
    _create_album_artists()
    _create_connector_album_artists()
    _add_track_columns()


def downgrade() -> None:
    """Drop everything in reverse dependency order.

    The columns' indexes and foreign keys go with the columns, and the
    policies and indexes with their tables. The pg_trgm extension stays:
    other indexes use it.
    """
    _take_turns_with_imports()
    for column in ("track_number", "disc_number", "connector_album_id"):
        op.drop_column("connector_tracks", column)
    op.drop_column("tracks", "album_id")
    op.drop_table("connector_album_artists")
    op.drop_table("album_artists")
    op.drop_table("album_mappings")
    op.drop_table("connector_albums")
    op.drop_table("albums")
