"""Canonical albums, the connector-album cache, credits and mappings.

Follows the artist stack: ``albums`` is the per-user canonical,
``connector_albums`` the global service-record cache (no ``user_id``, no RLS),
and ``album_mappings`` the per-user statement joining them. A canonical album
is the abstract work; a connector album is one service's edition of it.

Membership and order live elsewhere. ``tracks.album_id`` records which album a
track belongs to. ``connector_tracks`` records the edition a service files the
track under and its position there, because positions differ per edition.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql.schema import SchemaItem

from src.domain.entities.album import ALBUM_TYPES
from src.domain.entities.shared import JsonDict
from src.domain.entities.track_mapping import MAPPING_ORIGINS, MATCH_METHODS
from src.infrastructure.persistence.database.models.base import (
    BaseEntity,
    CreditMixin,
    PgArray,
    PgJsonb,
    PgUuidCol,
    UuidType,
    vocabulary_check,
)


class DBAlbum(BaseEntity):
    """A canonical album in one user's library.

    ``title`` and ``release_group_mbid`` are non-unique: same-title albums are
    real, and an external identifier is a reference, never a key. Identity
    uniqueness lives in ``album_mappings (user_id, connector_album_id)``.
    """

    __tablename__: str = "albums"

    user_id: Mapped[str] = mapped_column(String(), nullable=False)
    title: Mapped[str] = mapped_column(String(), nullable=False)
    # No single album artist. There is no "Various Artists" artist row.
    is_various: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # The MusicBrainz release-group primary type.
    album_type: Mapped[str | None] = mapped_column(String(16))
    # The MusicBrainz secondary types, lower case: compilation, live, remix, ...
    secondary_types: Mapped[list[str]] = mapped_column(
        PgArray(Text()), default=list, nullable=False
    )
    release_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_group_mbid: Mapped[str | None] = mapped_column(String(64))
    # When the services last answered for the album. NULL when none has.
    enriched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The ``ALBUM_LOOKUP_VERSION`` of the lookup that set ``enriched_at``. An
    # earlier release leaves it NULL.
    lookup_version: Mapped[int | None] = mapped_column(SmallInteger)

    mappings: Mapped[list[DBAlbumMapping]] = relationship(
        back_populates="album",
        passive_deletes=True,
        lazy="raise_on_sql",
    )
    # Read side of ``album_artists`` only: ``_shared/credits.py`` writes the rows.
    artist_credits: Mapped[list[DBAlbumArtist]] = relationship(
        viewonly=True,
        order_by="DBAlbumArtist.position",
        lazy="raise_on_sql",
    )

    # NOTE: the pg_trgm GIN index on ``title`` (``ix_albums_title_trgm``) is
    # created only via Alembic migration 067: the ORM cannot
    # express that it needs the pg_trgm extension.
    __table_args__: tuple[SchemaItem, ...] = (
        CheckConstraint(
            vocabulary_check("album_type", ALBUM_TYPES),
            name="album_type_vocabulary",
        ),
        Index("ix_albums_user_title", "user_id", "title"),
        Index("ix_albums_user_enriched_at", "user_id", "enriched_at"),
        # Non-unique by design: the MBID is a reference, not a key.
        Index("ix_albums_release_group_mbid", "release_group_mbid"),
    )


class DBConnectorAlbum(BaseEntity):
    """An album edition as one service states it.

    Global shared cache: no ``user_id`` and no RLS, like ``connector_tracks``.
    ``title`` is the service's edition title, unstripped.
    """

    __tablename__: str = "connector_albums"

    connector_name: Mapped[str] = mapped_column(String(32), nullable=False)
    connector_album_identifier: Mapped[str] = mapped_column(String(), nullable=False)
    title: Mapped[str] = mapped_column(String(), nullable=False)
    # The work the service files the edition under: a MusicBrainz release
    # group, a Discogs master.
    family_identifier: Mapped[str | None] = mapped_column(String())
    barcode: Mapped[str | None] = mapped_column(String())
    format: Mapped[str | None] = mapped_column(String())
    # As the service states it: "1997", "1997-05" or "1997-05-21".
    release_date: Mapped[str | None] = mapped_column(String())
    # ``[{"url", "width"}]``. NULL when none is stated, never a JSON null, which
    # would count as a statement and erase the covers.
    covers: Mapped[list[JsonDict] | None] = mapped_column(PgJsonb(none_as_null=True))
    raw_metadata: Mapped[JsonDict] = mapped_column(PgJsonb, nullable=False)
    last_updated: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    mappings: Mapped[list[DBAlbumMapping]] = relationship(
        passive_deletes=True,
        lazy="raise_on_sql",
    )

    __table_args__: tuple[SchemaItem, ...] = (
        UniqueConstraint(
            "connector_name",
            "connector_album_identifier",
            name="uq_connector_albums_identity",
        ),
        # Non-unique: services share barcodes, and editions reuse them.
        Index("ix_connector_albums_barcode", "barcode"),
    )


class DBAlbumMapping(BaseEntity):
    """Maps a connector album to a canonical album with confidence scoring.

    Live rows only — no supersession columns. Several rows per service per
    album are normal: each edition has its own id. ``is_primary`` picks the
    row the UI shows.

    MUST mirror migration 067 exactly. The schema gate compares the two.
    """

    __tablename__: str = "album_mappings"

    user_id: Mapped[str] = mapped_column(String(), nullable=False)
    # CASCADE: these rows are current identity, so a deleted album has no
    # history to strand.
    album_id: Mapped[UuidType] = mapped_column(
        PgUuidCol(as_uuid=True), ForeignKey("albums.id", ondelete="CASCADE")
    )
    # RESTRICT: the connector row is a shared cache entry other tenants' live
    # mappings may name.
    connector_album_id: Mapped[UuidType] = mapped_column(
        PgUuidCol(as_uuid=True),
        ForeignKey("connector_albums.id", ondelete="RESTRICT"),
    )
    connector_name: Mapped[str] = mapped_column(String(32), nullable=False)
    match_method: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[int]
    confidence_evidence: Mapped[JsonDict | None] = mapped_column(PgJsonb)
    origin: Mapped[str] = mapped_column(
        String(20), nullable=False, default="automatic", server_default="automatic"
    )
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Freshness signal, not evidence: re-encounter proves the connector album
    # exists, not that the canonical match is right.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    album: Mapped[DBAlbum] = relationship(
        back_populates="mappings",
        passive_deletes=True,
        lazy="raise_on_sql",
    )

    __table_args__: tuple[SchemaItem, ...] = (
        # The live key the generic assert conflicts on.
        UniqueConstraint(
            "user_id",
            "connector_album_id",
            name="uq_album_mappings_user_connector",
        ),
        # One primary per user-album-connector triple.
        Index(
            "uq_album_mappings_primary",
            "user_id",
            "album_id",
            "connector_name",
            unique=True,
            postgresql_where=text("is_primary = TRUE"),
        ),
        CheckConstraint(
            vocabulary_check("match_method", MATCH_METHODS),
            name="match_method_vocabulary",
        ),
        CheckConstraint(
            vocabulary_check("origin", MAPPING_ORIGINS),
            name="origin_vocabulary",
        ),
        Index("ix_album_mappings_album_lookup", "user_id", "album_id"),
    )


class DBAlbumArtist(CreditMixin, BaseEntity):
    """One artist credit on one album, at one position.

    ``artist_id`` is nullable and ``ON DELETE SET NULL``: an unresolved credit
    has no artist row yet, and the credit must survive without it.
    """

    __tablename__: str = "album_artists"

    user_id: Mapped[str] = mapped_column(String(), nullable=False)
    album_id: Mapped[UuidType] = mapped_column(
        PgUuidCol(as_uuid=True), ForeignKey("albums.id", ondelete="CASCADE")
    )
    artist_id: Mapped[UuidType | None] = mapped_column(
        PgUuidCol(as_uuid=True), ForeignKey("artists.id", ondelete="SET NULL")
    )

    __table_args__: tuple[SchemaItem, ...] = (
        UniqueConstraint(
            "album_id", "position", name="uq_album_artists_album_position"
        ),
        CheckConstraint("position >= 0", name="position_nonneg"),
        # The SET NULL FK needs its own index for the delete-time probe.
        Index("ix_album_artists_artist", "artist_id"),
        # "All albums by artist X", which is always user-scoped.
        Index("ix_album_artists_user_artist", "user_id", "artist_id"),
    )


class DBConnectorAlbumArtist(CreditMixin, BaseEntity):
    """One artist credit on one connector album, at one position.

    The connector twin of :class:`DBAlbumArtist`: a global record of what a
    service says about an album's line-up. ``connector_artist_id`` is NULL for
    a credit whose service gave no artist id.
    """

    __tablename__: str = "connector_album_artists"

    connector_album_id: Mapped[UuidType] = mapped_column(
        PgUuidCol(as_uuid=True),
        ForeignKey("connector_albums.id", ondelete="CASCADE"),
    )
    connector_artist_id: Mapped[UuidType | None] = mapped_column(
        PgUuidCol(as_uuid=True),
        ForeignKey(
            "connector_artists.id",
            ondelete="SET NULL",
            # The naming convention's name is over the 63-character limit.
            name="fk_connector_album_artists_connector_artist",
        ),
    )

    __table_args__: tuple[SchemaItem, ...] = (
        UniqueConstraint(
            "connector_album_id",
            "position",
            name="uq_connector_album_artists_album_position",
        ),
        CheckConstraint("position >= 0", name="position_nonneg"),
        # The SET NULL FK needs its own index for the delete-time probe.
        Index("ix_connector_album_artists_artist", "connector_artist_id"),
    )
