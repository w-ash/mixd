"""Canonical album persistence: save, look up, list, place tracks, enrich.

The listing, its paging and its totals are the shared
:class:`CanonicalRepository`. An album's tracks are the ``tracks`` rows that
name it; their order is an edition fact and is read from ``connector_tracks``.
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final, cast, override
from uuid import UUID

from attrs import evolve
from sqlalchemy import (
    Boolean,
    ColumnElement,
    DateTime,
    Integer,
    Result,
    Select,
    SQLColumnExpression,
    String,
    Subquery,
    Text,
    and_,
    case,
    cast as sa_cast,
    column as sa_column,
    distinct,
    exists,
    false,
    func,
    null,
    or_,
    select,
    true,
    union,
    union_all,
    update,
    values as sa_values,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    UUID as PGUUID,
    distinct_on,
    insert as pg_insert,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.domain.entities import ensure_utc
from src.domain.entities.album import Album, described_by_editions
from src.domain.entities.album_facts import cover_url
from src.domain.entities.playlist import MUSICBRAINZ_CONNECTOR
from src.domain.entities.shared import SortKey
from src.domain.entities.track import ConnectorArtistCredit
from src.domain.matching.album_enrichment import ALBUM_LOOKUP_VERSION
from src.domain.repositories.album import (
    ALBUM_SORTS,
    DEFAULT_ALBUM_SORT,
    AlbumEdition,
    AlbumIdentity,
    AlbumListingPage,
    AlbumSortBy,
    AlbumTrack,
)
from src.domain.repositories.track import DEFAULT_LIBRARY_SCOPE, LibraryScope
from src.infrastructure.persistence.database.live_rows import live_only
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumArtist,
    DBAlbumMapping,
    DBArtist,
    DBArtistMapping,
    DBConnectorAlbum,
    DBConnectorAlbumArtist,
    DBConnectorArtist,
    DBConnectorTrack,
    DBTrack,
    DBTrackArtist,
    DBTrackMapping,
)
from src.infrastructure.persistence.repositories._shared.artist_groups import (
    shown_as,
    shown_with,
)
from src.infrastructure.persistence.repositories._shared.canonical import (
    AttachSortColumn,
    CanonicalRepository,
)
from src.infrastructure.persistence.repositories._shared.credits import (
    write_canonical_credits,
)
from src.infrastructure.persistence.repositories._shared.mapping import MappingColumns
from src.infrastructure.persistence.repositories._shared.values import (
    insert_rows,
    uuid_pairs,
)
from src.infrastructure.persistence.repositories.album.connector import (
    ALBUM_MAPPING_SHAPE,
)
from src.infrastructure.persistence.repositories.album.mapper import (
    AlbumMapper,
    ConnectorAlbumMapper,
    read_covers,
)
from src.infrastructure.persistence.repositories.base_repo import rows_affected
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.track.library import (
    in_library,
    library_conditions,
)
from src.infrastructure.persistence.repositories.track.mapper import (
    CREDIT_LOADER,
    TrackMapper,
)

# Twice the largest box that a list shows a cover in.
_THUMBNAIL_PX: Final = 128

# For so few albums, the joins that the planner picks are fast enough in any case.
_FEW_ALBUMS: Final = 500


async def _read_with_hash_joins(
    session: AsyncSession, query: Select[UUID, UUID]
) -> Result[UUID, UUID]:
    """Run a read whose joins may not be nested loops.

    Until the statistics know a new user's rows, the planner expects one row in
    each table. Its nested loops then read all of them again for each credit, and
    10,000 credits take longer than a statement may. The shape of the query does
    not prevent it: the policies put ``user_id`` on each table, and the index on it
    looks as cheap as the one on the id. An error needs no reset: the rollback
    takes the setting back.
    """
    _ = await session.execute(select(func.set_config("enable_nestloop", "off", True)))
    rows = await session.execute(query)
    _ = await session.execute(select(func.set_config("enable_nestloop", "on", True)))
    return rows


def _library_tracks(
    user_id: str, *, few: bool = False
) -> Select[UUID | None, UUID, int]:
    """The library tracks on each album."""
    return select(
        DBTrack.album_id.label("owner_id"),
        DBTrack.id.label("track_id"),
        DBTrack.play_count,
    ).where(DBTrack.user_id == user_id, in_library(user_id, few=few))


def _evidenced_artists(
    user_id: str, album_ids: Sequence[UUID] | None = None, *, shown: bool = False
) -> Subquery:
    """The artist of each unlinked album credit, one row per credit.

    The columns are ``credit_id``, ``album_id``, ``position`` and ``artist_id``.

    The evidence is a credit of the same name that is linked: on one of the
    album's tracks, or on a service edition mapped to the album. A credit
    whose evidence names two artists has no row, and neither has one whose
    name the album credits twice, because the evidence is only a name. For the
    same reason, a track that credits the name twice is no evidence.

    ``shown`` is for a read that shows the user artists: it gives the artist that
    the evidence is shown as, so two artists of a group are one.
    """
    namesake = aliased(DBAlbumArtist)
    unlinked = [
        DBAlbumArtist.user_id == user_id,
        DBAlbumArtist.artist_id.is_(None),
        ~exists().where(
            namesake.album_id == DBAlbumArtist.album_id,
            namesake.credited_name == DBAlbumArtist.credited_name,
            namesake.id != DBAlbumArtist.id,
        ),
    ]
    if album_ids is not None:
        unlinked.append(DBAlbumArtist.album_id.in_(album_ids))
    credit = (
        DBAlbumArtist.id.label("credit_id"),
        DBAlbumArtist.album_id,
        DBAlbumArtist.position,
    )
    stated = union(
        select(*credit, func.any_value(DBTrackArtist.artist_id).label("artist_id"))
        .join(
            DBTrack,
            and_(
                DBTrack.album_id == DBAlbumArtist.album_id, DBTrack.user_id == user_id
            ),
        )
        .join(
            DBTrackArtist,
            and_(
                DBTrackArtist.track_id == DBTrack.id,
                DBTrackArtist.user_id == user_id,
                DBTrackArtist.credited_name == DBAlbumArtist.credited_name,
            ),
        )
        .where(*unlinked)
        .group_by(*credit, DBTrack.id)
        .having(func.count() == 1),
        select(*credit, DBArtistMapping.artist_id)
        .join(
            DBAlbumMapping,
            and_(
                DBAlbumMapping.album_id == DBAlbumArtist.album_id,
                DBAlbumMapping.user_id == user_id,
            ),
        )
        .join(
            DBConnectorAlbumArtist,
            and_(
                DBConnectorAlbumArtist.connector_album_id
                == DBAlbumMapping.connector_album_id,
                DBConnectorAlbumArtist.credited_name == DBAlbumArtist.credited_name,
            ),
        )
        .join(
            DBArtistMapping,
            and_(
                DBArtistMapping.connector_artist_id
                == DBConnectorAlbumArtist.connector_artist_id,
                DBArtistMapping.user_id == user_id,
            ),
        )
        .where(*unlinked),
    ).subquery()
    keys = (stated.c.credit_id, stated.c.album_id, stated.c.position)
    artist_id = shown_as() if shown else stated.c.artist_id
    agreed = (
        select(
            *keys,
            func.any_value(artist_id, type_=PGUUID(as_uuid=True)).label("artist_id"),
        )
        .group_by(*keys)
        .having(func.count(distinct(artist_id)) == 1)
    )
    if shown:
        agreed = agreed.join(DBArtist, DBArtist.id == stated.c.artist_id)
    return agreed.subquery()


def _stated_by_an_edition[T](
    user_id: str, value: SQLColumnExpression[T]
) -> ColumnElement[T | None]:
    """What the first of an album's mapped editions to state it says, primary first."""
    return (
        select(value)
        .select_from(DBAlbumMapping)
        .join(
            DBConnectorAlbum, DBConnectorAlbum.id == DBAlbumMapping.connector_album_id
        )
        .where(
            DBAlbumMapping.album_id == DBAlbum.id,
            DBAlbumMapping.user_id == user_id,
            DBAlbumMapping.connector_name != MUSICBRAINZ_CONNECTOR,
            value.is_not(None),
        )
        .order_by(DBAlbumMapping.is_primary.desc(), DBAlbumMapping.id)
        .limit(1)
        .correlate(DBAlbum)
        .scalar_subquery()
    )


def _edition_date(user_id: str) -> ColumnElement[datetime | None]:
    """The date that an edition states: a day, or the start of a month or a year.

    Read here and nowhere else, so that the page, the list and its order agree. A
    month or a day that does not exist is left out or moved on, never an error.
    """
    stated = DBConnectorAlbum.release_date
    month = r"^\d{4}-(0[1-9]|1[0-2])"
    year = sa_cast(func.substring(stated, r"^[1-9]\d{3}"), Integer)
    day = func.substring(stated, rf"{month.replace('(', '(?:')}-(0[1-9]|[12]\d|3[01])")
    start = func.make_date(
        year, func.coalesce(sa_cast(func.substring(stated, month), Integer), 1), 1
    )
    moved = start + func.coalesce(sa_cast(day, Integer), 1) - 1
    return _stated_by_an_edition(
        user_id,
        func.timezone("UTC", sa_cast(moved, DateTime()), type_=DateTime(timezone=True)),
    )


def _attach_shown_date(
    stmt: Select[DBAlbum], user_id: str
) -> tuple[Select[DBAlbum], ColumnElement[object]]:
    """The date that the album is shown with."""
    return stmt, func.coalesce(DBAlbum.release_date, _edition_date(user_id))


# Every sort the domain declares ``computed`` that is not a total. The keyset
# unit suite asserts that none is missing.
COMPUTED_SORT_COLUMNS: Final[Mapping[str, AttachSortColumn[DBAlbum]]] = {
    "shown_date": _attach_shown_date,
}


class AlbumRepository(CanonicalRepository[DBAlbum, Album]):
    """Repository for canonical album operations."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize repository with session and mapper."""
        super().__init__(
            session,
            model_class=DBAlbum,
            mapper=AlbumMapper(),
            mapping_columns=MappingColumns.of(
                DBAlbumMapping.__table__.c, ALBUM_MAPPING_SHAPE
            ),
            library_tracks=_library_tracks,
            mbid_column="release_group_mbid",
            computed_sorts=COMPUTED_SORT_COLUMNS,
        )

    @override
    def _looked_at(self) -> ColumnElement[datetime | None]:
        """A mark counts only when a lookup of this version set it."""
        return case(
            (DBAlbum.lookup_version == ALBUM_LOOKUP_VERSION, DBAlbum.enriched_at),
            else_=None,
        )

    @override
    def _lookup_mark(self) -> dict[str, object]:
        return super()._lookup_mark() | {"lookup_version": ALBUM_LOOKUP_VERSION}

    # ── reads ────────────────────────────────────────────────────────

    @db_operation("get_album_by_id")
    async def get_album_by_id(self, album_id: UUID, *, user_id: str) -> Album | None:
        """Get one album, scoped to the user."""
        album = await self._find_owned(album_id, user_id=user_id)
        if album is None:
            return None
        (shown,) = await self._as_shown([album], user_id=user_id)
        return shown

    async def _as_shown(self, albums: Sequence[Album], *, user_id: str) -> list[Album]:
        """The albums with what their editions and tracks say where nothing is stored."""
        return await self._with_edition_facts(
            await self._with_credit_artists(albums, user_id=user_id), user_id=user_id
        )

    async def _with_edition_facts(
        self, albums: Sequence[Album], *, user_id: str
    ) -> list[Album]:
        """The albums, with the type and the date of an edition where they have none."""
        without = [a.id for a in albums if a.album_type is None or not a.release_date]
        if not without:
            return list(albums)
        rows = await self.session.execute(
            select(
                DBAlbum.id,
                _stated_by_an_edition(user_id, DBConnectorAlbum.format),
                _edition_date(user_id),
            ).where(DBAlbum.id.in_(without), DBAlbum.user_id == user_id)
        )
        stated = {album_id: (format, released) for album_id, format, released in rows}
        return [
            described_by_editions(
                album,
                format=stated[album.id][0],
                released=ensure_utc(stated[album.id][1]),
            )
            if album.id in stated
            else album
            for album in albums
        ]

    async def _with_credit_artists(
        self, albums: Sequence[Album], *, user_id: str
    ) -> list[Album]:
        """The albums, with each unlinked credit given its evidenced artist."""
        unlinked = [
            album.id
            for album in albums
            if any(credit.artist_id is None for credit in album.artists)
        ]
        if not unlinked:
            return list(albums)
        evidence = _evidenced_artists(user_id, unlinked, shown=True)
        rows = await self.session.execute(
            select(
                cast("ColumnElement[UUID]", evidence.c.album_id),
                cast("ColumnElement[int]", evidence.c.position),
                cast("ColumnElement[UUID]", evidence.c.artist_id),
            )
        )
        found = {(album_id, position): artist for album_id, position, artist in rows}
        return [
            evolve(
                album,
                artists=[
                    evolve(
                        credit,
                        artist_id=credit.artist_id or found.get((album.id, position)),
                    )
                    for position, credit in enumerate(album.artists)
                ],
            )
            for album in albums
        ]

    @db_operation("get_album_tracks")
    async def get_album_tracks(
        self,
        album_id: UUID,
        *,
        user_id: str,
        library: LibraryScope = DEFAULT_LIBRARY_SCOPE,
    ) -> list[AlbumTrack]:
        """The album's tracks in disc and track order, each one time."""
        # Every position a service states for the album's tracks.
        stated = (
            select(
                DBTrackMapping.track_id,
                DBTrackMapping.is_primary,
                DBTrackMapping.connector_name,
                DBConnectorTrack.connector_album_id,
                DBConnectorTrack.disc_number,
                DBConnectorTrack.track_number,
                # NULL for a record that is on no edition of this album.
                DBAlbumMapping.is_primary.label("on_primary_edition"),
            )
            .join(
                DBConnectorTrack,
                DBConnectorTrack.id == DBTrackMapping.connector_track_id,
            )
            .join(DBTrack, DBTrack.id == DBTrackMapping.track_id)
            .outerjoin(
                DBAlbumMapping,
                and_(
                    DBAlbumMapping.connector_album_id
                    == DBConnectorTrack.connector_album_id,
                    DBAlbumMapping.album_id == album_id,
                    DBAlbumMapping.user_id == user_id,
                ),
            )
            .where(
                DBTrackMapping.user_id == user_id,
                live_only(DBTrackMapping),
                DBTrack.album_id == album_id,
                DBTrack.user_id == user_id,
                DBConnectorTrack.track_number.is_not(None),
            )
            .cte("stated")
        )
        edition = (
            select(stated.c.connector_album_id)
            .where(stated.c.on_primary_edition)
            .group_by(stated.c.connector_album_id)
            .order_by(
                func.count(stated.c.track_id.distinct()).desc(),
                stated.c.connector_album_id,
            )
            .limit(1)
            .scalar_subquery()
        )
        on_edition = func.coalesce(stated.c.connector_album_id == edition, false())
        placed = (
            select(stated.c.track_id, stated.c.disc_number, stated.c.track_number)
            .where(or_(on_edition, stated.c.is_primary))
            .ext(distinct_on(stated.c.track_id))
            .order_by(
                stated.c.track_id,
                on_edition.desc(),
                stated.c.on_primary_edition.is_(None),
                stated.c.is_primary.desc(),
                stated.c.connector_name,
                stated.c.disc_number,
                stated.c.track_number,
            )
            .subquery()
        )
        mapper = TrackMapper()
        disc_number = cast("ColumnElement[int | None]", placed.c.disc_number)
        track_number = cast("ColumnElement[int | None]", placed.c.track_number)
        rows = await self.session.execute(
            select(DBTrack, disc_number, track_number)
            .outerjoin(placed, placed.c.track_id == DBTrack.id)
            .where(
                DBTrack.album_id == album_id,
                DBTrack.user_id == user_id,
                *library_conditions(library, user_id=user_id),
            )
            .order_by(
                track_number.is_(None),
                # A one-disc payload can leave the disc out.
                func.coalesce(disc_number, 1),
                track_number,
                DBTrack.title,
                DBTrack.id,
            )
            .options(*mapper.get_default_relationships(), CREDIT_LOADER)
        )
        return [
            AlbumTrack(await mapper.to_domain(track), disc, number)
            for track, disc, number in rows
        ]

    @db_operation("get_cover_urls")
    async def get_cover_urls(
        self, album_ids: Sequence[UUID], *, user_id: str, min_width: int | None = None
    ) -> dict[UUID, str]:
        """The cover art of a batch, a primary edition's first."""
        if not album_ids:
            return {}
        rows = await self.session.execute(
            select(DBAlbumMapping.album_id, DBConnectorAlbum.covers)
            .join(
                DBConnectorAlbum,
                DBConnectorAlbum.id == DBAlbumMapping.connector_album_id,
            )
            .where(
                DBAlbumMapping.album_id.in_(album_ids),
                DBAlbumMapping.user_id == user_id,
                DBConnectorAlbum.covers.is_not(None),
            )
            .order_by(DBAlbumMapping.is_primary.desc(), DBAlbumMapping.id)
        )
        covers: dict[UUID, str] = {}
        for album_id, stated in rows:
            if (url := cover_url(read_covers(stated), min_width=min_width)) is not None:
                _ = covers.setdefault(album_id, url)
        return covers

    @db_operation("count_tracks_by_album")
    async def count_tracks_by_album(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, int]:
        """Count every track of each album, also the ones outside the library."""
        if not album_ids:
            return {}
        rows = await self.session.execute(
            select(DBTrack.album_id, func.count())
            .where(DBTrack.album_id.in_(album_ids), DBTrack.user_id == user_id)
            .group_by(DBTrack.album_id)
        )
        found = dict(rows.all())
        return {album_id: found.get(album_id, 0) for album_id in album_ids}

    @db_operation("find_editions")
    async def find_editions(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, list[AlbumEdition]]:
        """The service albums that a batch is on, the most tracks first."""
        if not album_ids:
            return {}
        held = union_all(
            select(
                DBTrack.album_id,
                DBConnectorTrack.connector_album_id,
                DBTrack.id,
                false().label("is_mapped"),
                false().label("is_primary"),
            )
            .join(DBTrackMapping, DBTrackMapping.track_id == DBTrack.id)
            .join(
                DBConnectorTrack,
                DBConnectorTrack.id == DBTrackMapping.connector_track_id,
            )
            .where(
                DBTrack.album_id.in_(album_ids),
                DBTrack.user_id == user_id,
                DBTrackMapping.user_id == user_id,
                live_only(DBTrackMapping),
            ),
            select(
                DBAlbumMapping.album_id,
                DBAlbumMapping.connector_album_id,
                sa_cast(null(), PGUUID(as_uuid=True)),
                true(),
                DBAlbumMapping.is_primary,
            ).where(
                DBAlbumMapping.album_id.in_(album_ids),
                DBAlbumMapping.user_id == user_id,
            ),
        ).subquery()
        tracks = func.count(held.c.id.distinct())
        rows = (
            await self.session.execute(
                select(
                    cast("ColumnElement[UUID]", held.c.album_id),
                    DBConnectorAlbum,
                    func.bool_or(held.c.is_mapped, type_=Boolean()),
                    func.bool_or(held.c.is_primary, type_=Boolean()),
                )
                .join(
                    DBConnectorAlbum, DBConnectorAlbum.id == held.c.connector_album_id
                )
                .group_by(held.c.album_id, DBConnectorAlbum.id)
                .order_by(tracks.desc(), DBConnectorAlbum.id)
                # Storing a payload changes a row that this read before.
                .execution_options(populate_existing=True)
            )
        ).all()
        credits = await self.connector_credits({record.id for _, record, *_ in rows})
        mapper = ConnectorAlbumMapper()
        editions: dict[UUID, list[AlbumEdition]] = {}
        for album_id, row, is_mapped, is_primary in rows:
            record = evolve(
                await mapper.to_domain(row), artists=credits.get(row.id, ())
            )
            editions.setdefault(album_id, []).append(
                AlbumEdition(record, is_mapped=is_mapped, is_primary=is_primary)
            )
        return editions

    async def connector_credits(
        self, record_ids: Collection[UUID]
    ) -> dict[UUID, list[ConnectorArtistCredit]]:
        """The services' own credits of a batch of their albums."""
        rows = await self.session.execute(
            select(
                DBConnectorAlbumArtist.connector_album_id,
                DBConnectorAlbumArtist.credited_name,
                DBConnectorArtist.connector_artist_identifier,
                DBConnectorAlbumArtist.join_phrase,
                DBConnectorAlbumArtist.role,
            )
            .outerjoin(
                DBConnectorArtist,
                DBConnectorArtist.id == DBConnectorAlbumArtist.connector_artist_id,
            )
            .where(DBConnectorAlbumArtist.connector_album_id.in_(record_ids))
            .order_by(
                DBConnectorAlbumArtist.connector_album_id,
                DBConnectorAlbumArtist.position,
            )
        )
        credits: dict[UUID, list[ConnectorArtistCredit]] = {}
        for record_id, name, identifier, join_phrase, role in rows:
            credits.setdefault(record_id, []).append(
                ConnectorArtistCredit(
                    credited_name=name,
                    connector_artist_identifier=identifier,
                    join_phrase=join_phrase,
                    role=role,
                )
            )
        return credits

    # ── listing ──────────────────────────────────────────────────────

    @db_operation("list_albums")
    async def list_albums(
        self,
        *,
        user_id: str,
        query: str | None = None,
        artist_id: UUID | None = None,
        sort_by: AlbumSortBy = DEFAULT_ALBUM_SORT,
        limit: int = 50,
        offset: int = 0,
        after_value: SortKey | None = None,
        after_id: UUID | None = None,
        include_total: bool = True,
    ) -> AlbumListingPage:
        """List albums with search, artist filter, sorting and pagination."""
        page = await self._fetch_listing(
            self._build_list_filters(user_id=user_id, query=query, artist_id=artist_id),
            user_id=user_id,
            sort=ALBUM_SORTS[sort_by],
            limit=limit,
            offset=offset,
            after_value=after_value,
            after_id=after_id,
            include_total=include_total,
        )
        album_ids = [album.id for album in page.entities]
        return AlbumListingPage(
            albums=await self._as_shown(page.entities, user_id=user_id),
            total=page.total,
            track_counts=page.totals.track_counts,
            play_counts=page.totals.play_counts,
            connector_names=await self._connector_names(album_ids, user_id=user_id),
            cover_urls=await self.get_cover_urls(
                album_ids, user_id=user_id, min_width=_THUMBNAIL_PX
            ),
            next_page_key=page.next_page_key,
        )

    def _build_list_filters(
        self, *, user_id: str, query: str | None, artist_id: UUID | None
    ) -> list[ColumnElement[bool]]:
        """WHERE conditions for :meth:`list_albums`, tenant scope aside."""
        conditions: list[ColumnElement[bool]] = []
        if query:
            pattern = f"%{query}%"
            conditions.append(
                or_(
                    DBAlbum.title.ilike(pattern),
                    DBAlbum.id.in_(
                        select(DBAlbumArtist.album_id).where(
                            DBAlbumArtist.user_id == user_id,
                            DBAlbumArtist.credited_name.ilike(pattern),
                        )
                    ),
                )
            )
        if artist_id:
            evidence = _evidenced_artists(user_id, shown=True)
            group = shown_with([artist_id], user_id=user_id)
            conditions.append(
                or_(
                    DBAlbum.id.in_(
                        select(DBAlbumArtist.album_id).where(
                            DBAlbumArtist.user_id == user_id,
                            DBAlbumArtist.artist_id.in_(group),
                        )
                    ),
                    DBAlbum.id.in_(
                        select(evidence.c.album_id).where(
                            evidence.c.artist_id.in_(group)
                        )
                    ),
                )
            )
        return conditions

    # ── writes ───────────────────────────────────────────────────────

    @db_operation("save_albums")
    async def save_albums(self, albums: Sequence[Album]) -> None:
        """Insert a batch of new canonical albums, then their credits."""
        if not albums:
            return
        _ = await insert_rows(
            self.session,
            pg_insert(DBAlbum).returning(DBAlbum.id),
            self._new_rows(albums),
        )
        await write_canonical_credits(
            self.session,
            DBAlbumArtist.album_id,
            {album.id: (album.user_id, album.artists) for album in albums},
        )

    @db_operation("set_identity")
    async def set_identity(
        self, identities: Sequence[AlbumIdentity], *, user_id: str
    ) -> None:
        """Write the release group and what it states, touching ``updated_at``."""
        if not identities:
            return
        stated = sa_values(
            sa_column("album_id", PGUUID(as_uuid=True)),
            sa_column("release_group_mbid", String()),
            sa_column("album_type", String()),
            sa_column("secondary_types", ARRAY(Text())),
            sa_column("release_date", DateTime(timezone=True)),
            name="identity_values",
        ).data([
            (
                identity.album_id,
                identity.release_group_mbid,
                identity.album_type,
                sorted(identity.secondary_types),
                identity.release_date,
            )
            for identity in identities
        ])
        _ = await self.session.execute(
            update(DBAlbum)
            .where(DBAlbum.id == stated.c.album_id, DBAlbum.user_id == user_id)
            .values(
                release_group_mbid=stated.c.release_group_mbid,
                album_type=stated.c.album_type,
                secondary_types=stated.c.secondary_types,
                release_date=func.coalesce(
                    # A batch with no dates gives ``VALUES`` an untyped NULL column.
                    sa_cast(stated.c.release_date, DateTime(timezone=True)),
                    DBAlbum.release_date,
                ),
                updated_at=datetime.now(UTC),
            )
        )

    @db_operation("mark_due")
    async def mark_due(self, entity_ids: Sequence[UUID], *, user_id: str) -> None:
        """Empty the mark on a batch, so that no other release's lookup restores it."""
        if not entity_ids:
            return
        locked = self._in_lock_order(entity_ids, user_id=user_id).cte("locked")
        _ = await self.session.execute(
            update(DBAlbum)
            .where(DBAlbum.id == locked.c.id)
            .values(enriched_at=None, lookup_version=None)
        )

    @db_operation("link_credit_artists")
    async def link_credit_artists(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> int:
        """Store the artist that each unlinked credit's evidence agrees on."""
        if not album_ids:
            return 0
        found = _evidenced_artists(user_id, album_ids)
        # Read first: joined into the update, the evidence is worked out per credit.
        read = select(found.c.credit_id, found.c.artist_id)
        rows = (
            await _read_with_hash_joins(self.session, read)
            if len(album_ids) > _FEW_ALBUMS
            else await self.session.execute(read)
        )
        evidence = uuid_pairs(
            "evidence", "credit_id", "artist_id", dict(rows.tuples().all())
        )
        result = await self.session.execute(
            update(DBAlbumArtist)
            .where(
                DBAlbumArtist.id == evidence.c.credit_id,
                # Read again on the locked row: another transaction can link
                # the credit while this one waits for it.
                DBAlbumArtist.artist_id.is_(None),
            )
            .values(artist_id=evidence.c.artist_id, updated_at=datetime.now(UTC))
        )
        return rows_affected(result)

    @db_operation("set_credits")
    async def set_credits(self, albums: Sequence[Album], *, user_id: str) -> None:
        """Replace the credits and ``is_various`` of a batch."""
        owned: set[UUID] = set()
        for is_various in (False, True):
            changed = [a.id for a in albums if a.is_various is is_various]
            if changed:
                owned |= set(
                    await self.session.scalars(
                        update(DBAlbum)
                        .where(DBAlbum.id.in_(changed), DBAlbum.user_id == user_id)
                        .values(is_various=is_various, updated_at=datetime.now(UTC))
                        .returning(DBAlbum.id)
                    )
                )
        await write_canonical_credits(
            self.session,
            DBAlbumArtist.album_id,
            {
                album.id: (user_id, album.artists)
                for album in albums
                if album.id in owned
            },
        )

    @db_operation("set_track_albums")
    async def set_track_albums(
        self, placements: Mapping[UUID, UUID], *, user_id: str
    ) -> int:
        """Put each track with no album on its album; both must belong to the user."""
        if not placements:
            return 0
        placed = uuid_pairs("track_placements", "track_id", "album_id", placements)
        stmt = (
            update(DBTrack)
            .where(
                DBTrack.id == placed.c.track_id,
                DBTrack.user_id == user_id,
                DBTrack.album_id.is_(None),
                DBAlbum.id == placed.c.album_id,
                DBAlbum.user_id == user_id,
            )
            .values(album_id=placed.c.album_id, updated_at=datetime.now(UTC))
        )
        return rows_affected(await self.session.execute(stmt))
