"""One repository base for the per-user entities that a library's tracks belong to.

An artist and an album are both a small per-user row that connector records map
to and tracks count under, and both are browsed through one keyset-paged
listing. :class:`CanonicalRepository` is what the two share; each subclass adds
its own filters, side maps and writes.

The listing selects its sort column, stored or computed, beside each row: one
expression orders the page, seeks it and gives the cursor value. A sort by a
total aggregates the whole library, and the page reads that total from the sort
column. Every other total is aggregated for the page's entities only.

Every query names ``user_id`` in its WHERE clause: repository scoping is the
tenant isolation, and RLS is only its backstop.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from attrs import define
from sqlalchemy import (
    ColumnElement,
    Select,
    Subquery,
    and_,
    delete,
    func,
    not_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.repositories.keyset import KeysetSort
from src.infrastructure.persistence.database.models import DatabaseModel
from src.infrastructure.persistence.database.models.base import BaseEntity
from src.infrastructure.persistence.repositories._shared.mapping import (
    MappingColumns,
)
from src.infrastructure.persistence.repositories._shared.values import in_batch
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


def join_totals[DBM: BaseEntity](
    stmt: Select[DBM], totals: Subquery, *, owner: type[DBM]
) -> tuple[Select[DBM], ColumnElement[object]]:
    """Attach ``(owner_id, n)`` rows as a sort column; an owner with no row has 0."""
    return (
        stmt.outerjoin(totals, totals.c.owner_id == owner.id),
        func.coalesce(totals.c.n, 0),
    )


@define(frozen=True, slots=True)
class EntityPage[M]:
    """One listing page before the entity's own side maps."""

    entities: list[M]
    total: int | None
    track_counts: dict[UUID, int]
    # What the page is ordered by, per entity.
    sort_values: dict[UUID, object]
    next_page_key: tuple[object, UUID] | None


class CanonicalRepository[DBM: BaseEntity, M](BaseRepository[DBM, M]):
    """Reads and writes shared by the per-user canonical entities."""

    user_id_col: ColumnElement[str]
    mapping_columns: MappingColumns
    track_counts: Callable[[str], Subquery]
    computed_sorts: Mapping[str, AttachSortColumn[DBM]]

    def __init__(
        self,
        session: AsyncSession,
        *,
        model_class: type[DBM],
        mapper: ModelMapper[DBM, M],
        mapping_columns: MappingColumns,
        track_counts: Callable[[str], Subquery],
        computed_sorts: Mapping[str, AttachSortColumn[DBM]] | None = None,
    ) -> None:
        """Initialize with the entity's model, mapping table and track count.

        ``track_counts`` gives a user's tracks per entity, as ``(owner_id, n)``
        rows; an entity with no tracks has no row. ``computed_sorts`` has an
        entry for each computed sort but ``track_count``, which is attached here.
        """
        super().__init__(session=session, model_class=model_class, mapper=mapper)
        self.user_id_col = cast(
            "ColumnElement[str]", model_class.__table__.c["user_id"]
        )
        self.mapping_columns = mapping_columns
        self.track_counts = track_counts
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

    async def _least_recently_touched(
        self,
        due: ColumnElement[bool],
        *after: ColumnElement[datetime | None],
        user_id: str,
        limit: int,
        excluding: Collection[UUID],
    ) -> list[M]:
        """The user's entities that match ``due``, oldest ``updated_at`` first.

        ``after`` are the columns that decide before ``updated_at`` does.
        """
        if excluding:
            entity_id = self.model_class.id
            due = and_(due, not_(in_batch([entity_id], [(i,) for i in excluding])))
        rows = await self._execute_query(
            self
            .with_default_relationships(self.select())
            .where(self.user_id_col == user_id, due)
            .order_by(
                *after, self.model_class.updated_at.asc(), self.model_class.id.asc()
            )
            .limit(limit)
        )
        return [await self.mapper.to_domain(row) for row in rows]

    async def _count_due(self, due: ColumnElement[bool], *, user_id: str) -> int:
        """How many of the user's entities match ``due``."""
        counted = await self.session.execute(
            self.count([self.user_id_col == user_id, due])
        )
        return counted.scalar_one()

    async def _count_tracks(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, int]:
        """The user's tracks per entity, in one grouped query."""
        return await self._totals_of(entity_ids, self.track_counts(user_id))

    async def _totals_of(
        self, entity_ids: Sequence[UUID], totals: Subquery
    ) -> dict[UUID, int]:
        """The ``n`` of each entity in ``(owner_id, n)`` rows."""
        if not entity_ids:
            return {}
        owner_id: ColumnElement[UUID] = totals.c.owner_id
        n: ColumnElement[int] = totals.c.n
        result = await self.session.execute(
            select(owner_id, n).where(owner_id.in_(entity_ids))
        )
        found = dict(result.all())
        # An entity with no row is a zero, not an absence: callers render the
        # number straight from this map.
        return {entity_id: found.get(entity_id, 0) for entity_id in entity_ids}

    async def _connector_names(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, list[str]]:
        """Which services each entity is mapped to, as sorted name lists."""
        if not entity_ids:
            return {}
        cols = self.mapping_columns
        result = await self.session.execute(
            select(cols.owner_id, cols.connector_name)
            .where(cols.owner_id.in_(entity_ids), cols.user_id == user_id, cols.live)
            .distinct()
        )
        names: dict[UUID, list[str]] = {}
        for entity_id, connector_name in result:
            names.setdefault(entity_id, []).append(connector_name)
        return {entity_id: sorted(found) for entity_id, found in names.items()}

    def _attach_sort(
        self, stmt: Select[DBM], sort: KeysetSort, *, user_id: str
    ) -> tuple[Select[DBM], ColumnElement[object]]:
        """The statement and the column that ``sort`` orders by."""
        if not sort.computed:
            return stmt, self.sort_column(sort)
        if sort.column != "track_count":
            return self.computed_sorts[sort.column](stmt, user_id)
        return join_totals(stmt, self.track_counts(user_id), owner=self.model_class)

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
        """One page of the user's entities that match, with their track counts."""
        scoped = [self.user_id_col == user_id, *conditions]
        total: int | None = None
        if include_total:
            total = (
                await self.session.execute(
                    select(func.count()).select_from(self.model_class).where(*scoped)
                )
            ).scalar_one()
            if total == 0:
                return EntityPage([], 0, {}, {}, None)

        stmt, sort_col = self._attach_sort(
            self.with_default_relationships(self.select()).where(*scoped),
            sort,
            user_id=user_id,
        )
        paged: Select[DBM, object] = stmt.add_columns(sort_col)
        rows, has_more = await self._fetch_page_tuples(
            paged,
            sort=sort,
            limit=limit,
            offset=offset,
            after_value=after_value,
            after_id=after_id,
            column=sort_col,
        )
        sort_values: dict[UUID, object] = {row.id: value for row, value in rows}
        return EntityPage(
            entities=[await self.mapper.to_domain(row) for row, _ in rows],
            total=total,
            track_counts=(
                cast("dict[UUID, int]", sort_values)
                if sort.column == "track_count"
                else await self._count_tracks(list(sort_values), user_id=user_id)
            ),
            sort_values=sort_values,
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
