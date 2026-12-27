"""One repository base for the per-user entities that a library's tracks belong to.

An artist and an album are both a small per-user row that connector records map
to and tracks count under, and both are browsed through one keyset-paged
listing. :class:`CanonicalRepository` is what the two share; each subclass adds
its own filters, side maps and writes.

An entity is in the library when one of its tracks is. A subclass names those
tracks once, and the listing, its totals and what is due for a lookup all read them.

The listing selects its sort column, stored or computed, beside each row: one
expression orders the page, seeks it and gives the cursor value. A sort by a
total aggregates the library, or the filter's matches there, and that one
aggregate also says which entities are in it. The totals that a page shows are aggregated for its own
entities only.

Every query names ``user_id`` in its WHERE clause: repository scoping is the
tenant isolation, and RLS is only its backstop.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final, Protocol, cast
from uuid import UUID

from attrs import define
from sqlalchemy import (
    ColumnElement,
    Select,
    Subquery,
    and_,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.matching.batch_answers import ASK_AGAIN_AFTER
from src.domain.repositories.keyset import KeysetSort
from src.domain.repositories.track import LibraryTotals
from src.infrastructure.persistence.database.models import DatabaseModel
from src.infrastructure.persistence.database.models.base import BaseEntity
from src.infrastructure.persistence.repositories._shared.mapping import (
    MappingColumns,
)
from src.infrastructure.persistence.repositories.base_repo import (
    BaseRepository,
    rows_affected,
)
from src.infrastructure.persistence.repositories.mappers import ModelMapper
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

# Attaches a sort column that the entity's table does not store. It takes the
# listing statement and the user id. It gives the statement with what the
# column needs joined, and the column that the page orders by, seeks by and
# selects for its cursor value.
type AttachSortColumn[DBM: DatabaseModel] = Callable[
    [Select[DBM], str], tuple[Select[DBM], ColumnElement[object]]
]


class LibraryTracks(Protocol):
    """The library tracks of a user as ``(owner_id, track_id, play_count)`` rows.

    A row can occur more than once, and ``owner_id`` can be NULL. ``few`` is as in
    :func:`~src.infrastructure.persistence.repositories.track.library.in_library`.
    """

    def __call__(
        self, user_id: str, *, few: bool = False
    ) -> Select[UUID | None, UUID, int]: ...


# The sums over an entity's library tracks that a listing can be sorted by.
TOTALS: Final = ("track_count", "play_count")


@define(frozen=True, slots=True)
class EntityPage[M]:
    """One listing page before the entity's own side maps."""

    entities: list[M]
    total: int | None
    totals: LibraryTotals
    next_page_key: tuple[object, UUID] | None


class CanonicalRepository[DBM: BaseEntity, M](BaseRepository[DBM, M]):
    """Reads and writes shared by the per-user canonical entities."""

    user_id_col: ColumnElement[str]
    mapping_columns: MappingColumns
    library_tracks: LibraryTracks
    mbid_column: str
    computed_sorts: Mapping[str, AttachSortColumn[DBM]]

    def __init__(
        self,
        session: AsyncSession,
        *,
        model_class: type[DBM],
        mapper: ModelMapper[DBM, M],
        mapping_columns: MappingColumns,
        library_tracks: LibraryTracks,
        mbid_column: str,
        computed_sorts: Mapping[str, AttachSortColumn[DBM]] | None = None,
    ) -> None:
        """Initialize with the entity's model, mapping table and library tracks.

        ``mbid_column`` is where the table keeps the MusicBrainz id.
        ``computed_sorts`` has an entry for each computed sort that is not one
        of ``TOTALS``.
        """
        super().__init__(session=session, model_class=model_class, mapper=mapper)
        self.user_id_col = cast(
            "ColumnElement[str]", model_class.__table__.c["user_id"]
        )
        self.mapping_columns = mapping_columns
        self.library_tracks = library_tracks
        self.mbid_column = mbid_column
        self.computed_sorts = computed_sorts or {}

    def _new_rows(self, entities: Sequence[M]) -> list[dict[str, object]]:
        """The insert rows of new entities, timestamps stamped."""
        rows = [self._column_values(entity) for entity in entities]
        self._add_timestamps(rows)
        return rows

    async def _find_owned(self, entity_id: UUID, *, user_id: str) -> M | None:
        """One entity, or None when it is absent or another tenant's."""
        row = await self._execute_query_one(
            self.with_default_relationships(
                self.select_by_id(entity_id).where(self.user_id_col == user_id)
            )
        )
        return None if row is None else await self.mapper.to_domain(row)

    @db_operation("get_owned")
    async def get_owned(self, entity_ids: Sequence[UUID], *, user_id: str) -> list[M]:
        """The entities of a batch that the user has."""
        rows = await self._execute_query(
            self
            .with_default_relationships(self.select_by_ids(list(entity_ids)))
            .where(self.user_id_col == user_id)
            # A write through Core can have changed a row since it was read.
            .execution_options(populate_existing=True)
        )
        return [await self.mapper.to_domain(row) for row in rows]

    def _browsed(self) -> list[ColumnElement[bool]]:
        """The rows that a listing shows, of those in the library. All of them."""
        return []

    def _owned_by(
        self,
        owner_id: ColumnElement[UUID | None],
        among: Sequence[UUID] | Select[UUID],
        *,
        user_id: str,
    ) -> ColumnElement[bool]:
        """Whether a library track belongs to one of these entities."""
        del user_id
        return owner_id.in_(among)

    def _asked_again(self) -> ColumnElement[bool]:
        """Whether an answer about the entity gets old: MusicBrainz did not know it."""
        return self.model_class.__table__.c[self.mbid_column].is_(None)

    def _looked_at(self) -> ColumnElement[datetime | None]:
        """When the services last answered for the entity, or NULL."""
        return cast(
            "ColumnElement[datetime | None]",
            self.model_class.__table__.c["enriched_at"],
        )

    def _lookup_mark(self) -> dict[str, object]:
        """The column values that say that the services answered now."""
        return {"enriched_at": datetime.now(UTC)}

    def _listed(
        self, has_library_track: ColumnElement[bool], *, user_id: str
    ) -> ColumnElement[bool]:
        """Whether an entity is in the library, given whether a track of it is."""
        del user_id
        return has_library_track

    def _in_library(self, user_id: str) -> ColumnElement[bool]:
        """Whether an entity is in the library, looked up for each row."""
        tracks = self.library_tracks(user_id)
        owner_id: ColumnElement[UUID | None] = tracks.selected_columns.owner_id
        return self._listed(
            tracks
            .where(owner_id == self.model_class.id)
            .correlate(self.model_class)
            .exists(),
            user_id=user_id,
        )

    def _library_totals(
        self, among: Sequence[UUID] | Select[UUID] | None = None, *, user_id: str
    ) -> Subquery:
        """``TOTALS`` of each entity that has a library track, by ``owner_id``.

        ``among`` limits the sum to those entities. Without it, the sum is over
        the whole library.
        """
        by_id = among is not None and not isinstance(among, Select)
        tracks = self.library_tracks(user_id, few=by_id)
        owner_id: ColumnElement[UUID | None] = tracks.selected_columns.owner_id
        wanted = (
            owner_id.is_not(None)
            if among is None
            else self._owned_by(owner_id, among, user_id=user_id)
        )
        distinct = tracks.where(wanted).distinct().subquery()
        return (
            select(
                distinct.c.owner_id,
                func.count().label("track_count"),
                func.sum(distinct.c.play_count).label("play_count"),
            )
            .group_by(distinct.c.owner_id)
            .subquery()
        )

    @db_operation("list_due_ids")
    async def list_due_ids(
        self, *, user_id: str, limit: int | None = None
    ) -> list[UUID]:
        """The library's entities that :func:`is_due` names, the unidentified first."""
        columns = self.model_class.__table__.c
        is_identified = columns[self.mbid_column].is_not(None)
        looked_at = self._looked_at()
        long_ago = datetime.now(UTC) - ASK_AGAIN_AFTER
        ids = await self.session.scalars(
            select(self.model_class.id)
            .where(
                self.user_id_col == user_id,
                self._in_library(user_id),
                or_(
                    looked_at.is_(None),
                    and_(self._asked_again(), looked_at < long_ago),
                ),
            )
            .order_by(is_identified, looked_at.asc().nulls_first(), self.model_class.id)
            .limit(limit)
        )
        return list(ids)

    @db_operation("mark_enriched")
    async def mark_enriched(self, entity_ids: Sequence[UUID], *, user_id: str) -> None:
        """Stamp ``enriched_at`` on a batch."""
        if not entity_ids:
            return
        locked = self._in_lock_order(entity_ids, user_id=user_id).cte("locked")
        _ = await self.session.execute(
            update(self.model_class)
            .where(self.model_class.id == locked.c.id)
            .values(self._lookup_mark())
        )

    async def _totals_of(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> LibraryTotals:
        """The totals of a batch, in one grouped query."""
        totals = LibraryTotals(
            dict.fromkeys(entity_ids, 0), dict.fromkeys(entity_ids, 0)
        )
        if not entity_ids:
            return totals
        summed = self._library_totals(entity_ids, user_id=user_id)
        rows = await self.session.execute(
            select(
                cast("ColumnElement[UUID]", summed.c.owner_id),
                cast("ColumnElement[int]", summed.c.track_count),
                cast("ColumnElement[int]", summed.c.play_count),
            )
        )
        for entity_id, tracks, plays in rows:
            totals.track_counts[entity_id] = tracks
            totals.play_counts[entity_id] = plays
        return totals

    def _services_of(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Select[UUID, str]:
        """Each entity of a batch with each service that it is mapped to."""
        cols = self.mapping_columns
        return select(cols.owner_id, cols.connector_name).where(
            cols.owner_id.in_(entity_ids), cols.user_id == user_id, cols.live
        )

    async def _connector_names(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, list[str]]:
        """Which services each entity is mapped to, as sorted name lists."""
        if not entity_ids:
            return {}
        result = await self.session.execute(
            self._services_of(entity_ids, user_id=user_id).distinct()
        )
        names: dict[UUID, list[str]] = {}
        for entity_id, connector_name in result:
            names.setdefault(entity_id, []).append(connector_name)
        return {entity_id: sorted(found) for entity_id, found in names.items()}

    def _library_listing(
        self,
        conditions: Sequence[ColumnElement[bool]],
        sort: KeysetSort,
        *,
        user_id: str,
    ) -> tuple[Select[DBM], ColumnElement[object]]:
        """The library's entities that match, and the column that ``sort`` orders by."""
        stmt = self.select().where(
            self.user_id_col == user_id, *self._browsed(), *conditions
        )
        if sort.column in TOTALS:
            # Naming the matches pays only when they are few: a filter's are.
            among = stmt.with_only_columns(self.model_class.id) if conditions else None
            totals = self._library_totals(among, user_id=user_id)
            stmt = stmt.outerjoin(totals, totals.c.owner_id == self.model_class.id)
            has_library_track = totals.c.owner_id.is_not(None)
            return (
                stmt.where(self._listed(has_library_track, user_id=user_id)),
                func.coalesce(totals.c[sort.column], 0),
            )
        stmt = stmt.where(self._in_library(user_id))
        if sort.computed:
            return self.computed_sorts[sort.column](stmt, user_id)
        return stmt, self.sort_column(sort)

    async def _fetch_listing(
        self,
        conditions: Sequence[ColumnElement[bool]],
        *,
        user_id: str,
        sort: KeysetSort,
        limit: int,
        offset: int,
        after_value: object,
        after_id: UUID | None,
        include_total: bool,
    ) -> EntityPage[M]:
        """One page of the library's entities that match, with their totals."""
        stmt, sort_col = self._library_listing(conditions, sort, user_id=user_id)
        total: int | None = None
        if include_total:
            counted = await self.session.execute(
                stmt.with_only_columns(func.count(), maintain_column_froms=True)
            )
            total = counted.scalar_one()
            if total == 0:
                return EntityPage([], 0, LibraryTotals({}, {}), None)

        paged: Select[DBM, object] = self.with_default_relationships(stmt).add_columns(
            sort_col
        )
        rows, has_more = await self._fetch_page_tuples(
            paged,
            sort=sort,
            limit=limit,
            offset=offset,
            after_value=after_value,
            after_id=after_id,
            column=sort_col,
        )
        return EntityPage(
            entities=[await self.mapper.to_domain(row) for row, _ in rows],
            total=total,
            totals=await self._totals_of([row.id for row, _ in rows], user_id=user_id),
            next_page_key=(rows[-1][1], rows[-1][0].id) if has_more else None,
        )

    @db_operation("touch")
    async def touch(self, entity_ids: Sequence[UUID], *, user_id: str) -> int:
        """Move ``updated_at`` on a batch, and count the rows that are there."""
        if not entity_ids:
            return 0
        locked = self._in_lock_order(entity_ids, user_id=user_id).cte("locked")
        return rows_affected(
            await self.session.execute(
                update(self.model_class)
                .where(self.model_class.id == locked.c.id)
                .values(updated_at=datetime.now(UTC))
            )
        )

    @db_operation("lock")
    async def lock(self, entity_ids: Sequence[UUID], *, user_id: str) -> set[UUID]:
        """Lock a batch until the transaction ends; return the ids that are there."""
        if not entity_ids:
            return set()
        locked = await self.session.execute(
            self._in_lock_order(entity_ids, user_id=user_id)
        )
        return set(locked.scalars())

    def _in_lock_order(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Select[UUID]:
        """The user's entities of a batch, each one locked as its id comes up.

        One order for every batch keeps two of them from deadlocking. The lock
        still lets another transaction write a row that refers to the entity.
        """
        return (
            select(self.model_class.id)
            .where(self.model_class.id.in_(entity_ids), self.user_id_col == user_id)
            .order_by(self.model_class.id)
            .with_for_update(key_share=True)
        )

    @db_operation("discard")
    async def discard(self, entity_ids: Sequence[UUID], *, user_id: str) -> None:
        """Delete a batch in one statement."""
        if not entity_ids:
            return
        await self.session.execute(
            delete(self.model_class).where(
                self.model_class.id.in_(entity_ids), self.user_id_col == user_id
            )
        )
