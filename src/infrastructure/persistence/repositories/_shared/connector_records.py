"""One connector-record repository for every typed entity.

A service's records live in a global cache table (``connector_artists``) and
are joined to per-user canonicals through a typed mapping table.
:class:`ConnectorRecordRepository` is the operations over that pair, addressed
by a :class:`ConnectorRecordShape`; the mapping half is the generic
:class:`MappingRepository` it is given.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from attrs import define
from sqlalchemy import FromClause, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.interfaces import ORMOption

from src.domain.repositories.connector_record import MappedRecord
from src.domain.repositories.mapping import MappingAssertion
from src.infrastructure.persistence.database.models import DatabaseModel
from src.infrastructure.persistence.repositories._shared.mapping import (
    MappingRepository,
)
from src.infrastructure.persistence.repositories._shared.values import insert_rows
from src.infrastructure.persistence.repositories.base_repo import BaseRepository
from src.infrastructure.persistence.repositories.mappers import ModelMapper
from src.infrastructure.persistence.repositories.repo_decorator import db_operation


@define(frozen=True, slots=True)
class ConnectorRecordShape:
    """How one connector-record table is addressed, and who may write what.

    ``identifier_col`` is the service's own id for the entity, spelled the same
    on the table and on the domain record; with ``connector_name`` it is the
    table's unique key. ``augment_cols`` are the columns a caller without the
    service's payload may fill while they are NULL, and that no caller erases.
    ``merge_cols`` are JSONB objects where a later payload's keys are laid over
    the stored ones, because the service's payloads do not all state the same
    keys.
    """

    identifier_col: str
    augment_cols: tuple[str, ...] = ()
    merge_cols: tuple[str, ...] = ()

    @property
    def lookup_keys(self) -> list[str]:
        """The columns of the unique key."""
        return ["connector_name", self.identifier_col]


class ConnectorRecordRepository[
    DBRecord: DatabaseModel,
    Record,
    DBOwner: DatabaseModel,
    Owner,
](BaseRepository[DBRecord, Record]):
    """The connector-record cache of one entity, and its mappings to canonicals.

    The mapper's ``to_db`` states the columns a record writes.
    """

    shape: ConnectorRecordShape
    table: FromClause
    mappings: MappingRepository[DatabaseModel, object]
    owner_model: type[DBOwner]
    owner_mapper: ModelMapper[DBOwner, Owner]

    def __init__[DBM: DatabaseModel, M](
        self,
        session: AsyncSession,
        *,
        model_class: type[DBRecord],
        mapper: ModelMapper[DBRecord, Record],
        shape: ConnectorRecordShape,
        mappings: MappingRepository[DBM, M],
        owner_model: type[DBOwner],
        owner_mapper: ModelMapper[DBOwner, Owner],
    ) -> None:
        super().__init__(session=session, model_class=model_class, mapper=mapper)
        self.shape = shape
        self.table = model_class.__table__
        # Only the entity-neutral half of the mapping repository is used here,
        # so its own type parameters are dropped rather than carried.
        self.mappings = cast("MappingRepository[DatabaseModel, object]", mappings)
        self.owner_model = owner_model
        self.owner_mapper = owner_mapper

    # ── the record cache ─────────────────────────────────────────────

    def _rows_of(
        self, connector_name: str, records: Sequence[Record]
    ) -> list[dict[str, object]]:
        """The column values ``to_db`` sets for each record, freshness stamped.

        Sorted by identifier: the table is global, so two users' batches lock
        the same rows, and one order for every batch is what stops them from
        deadlocking. The sort is stable, so the last duplicate still wins.
        """
        now = datetime.now(UTC)
        rows: list[dict[str, object]] = []
        for record in sorted(records, key=self._identifier_of):
            row = self._column_values(record)
            rows.append(
                row
                | {
                    "connector_name": connector_name,
                    "last_updated": row.get("last_updated") or now,
                }
            )
        return rows

    @db_operation("upsert_records")
    async def upsert_records(
        self, connector_name: str, records: Sequence[Record]
    ) -> dict[str, Record]:
        """Store a service's own records, keyed by connector identifier.

        A payload that omits an augmentable column, or a key of a merged one,
        does not erase it.
        """
        stored = await self.bulk_upsert(
            self._rows_of(connector_name, records),
            lookup_keys=self.shape.lookup_keys,
            keep_when_null=self.shape.augment_cols,
            merge_cols=self.shape.merge_cols,
        )
        return self._by_identifier(stored)

    @db_operation("ensure_records")
    async def ensure_records(
        self, connector_name: str, records: Sequence[Record]
    ) -> dict[str, Record]:
        """Insert the absent records, touch the present ones, return the stored rows.

        The insert decides both. ``COALESCE`` reads the row as the conflict
        finds it, so a value a concurrent writer committed first is kept.
        """
        if not records:
            return {}

        rows = self._deduplicate_batch(
            self._rows_of(connector_name, records),
            self.shape.lookup_keys,
            label="ensure_records",
        )
        self._add_timestamps(rows)
        insert = pg_insert(self.model_class)
        async with self.session.begin_nested():
            result = await insert_rows(
                self.session,
                insert
                .on_conflict_do_update(
                    index_elements=self.shape.lookup_keys,
                    set_={
                        "last_updated": insert.excluded["last_updated"],
                        **{
                            name: func.coalesce(
                                self.table.c[name], insert.excluded[name]
                            )
                            for name in self.shape.augment_cols
                        },
                    },
                )
                .returning(self.model_class)
                # The caller reads the stored row back. Without this the ORM
                # hands over whatever the identity map already holds, so a row
                # this transaction loaded earlier comes back with a stale
                # ``last_updated`` and the touch looks like it never happened.
                .execution_options(populate_existing=True),
                rows,
            )
            stored = list(result.scalars().all())
        return self._by_identifier(await self.mapper.map_collection(stored))

    @db_operation("find_records")
    async def find_records(
        self, connector_name: str, identifiers: Sequence[str]
    ) -> dict[str, Record]:
        """The stored records for a connector's identifiers, keyed by identifier."""
        if not identifiers:
            return {}
        return self._by_identifier(
            await self.find_by([
                self.table.c["connector_name"] == connector_name,
                self.table.c[self.shape.identifier_col].in_(identifiers),
            ])
        )

    def _identifier_of(self, record: Record) -> str:
        return cast("str", getattr(record, self.shape.identifier_col))

    def _by_identifier(self, records: Sequence[Record]) -> dict[str, Record]:
        return {self._identifier_of(record): record for record in records}

    # ── records through their mappings ───────────────────────────────

    @db_operation("find_owners_by_record_ids")
    async def find_owners_by_record_ids(
        self, record_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, Owner]:
        """Canonical entities reachable from record row ids through live mappings."""
        if not record_ids:
            return {}
        cols = self.mappings.columns
        owner = self.owner_model.__table__.c
        result = await self.session.execute(
            select(cols.connector_id, self.owner_model)
            .join(self.owner_model, cols.owner_id == self.owner_model.id)
            .where(
                cols.connector_id.in_(record_ids),
                cols.user_id == user_id,
                owner["user_id"] == user_id,
                cols.live,
            )
            .options(
                *cast(
                    "Sequence[ORMOption]",
                    self.owner_mapper.get_default_relationships(),
                )
            )
        )
        return {
            record_id: await self.owner_mapper.to_domain(row)
            for record_id, row in result.tuples()
        }

    @db_operation("get_full_mappings")
    async def get_full_mappings(
        self, owner_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, list[MappedRecord[Record]]]:
        """Every live mapping of each canonical entity with its record, primary first."""
        if not owner_ids:
            return {}
        cols = self.mappings.columns
        result = await self.session.execute(
            select(
                cols.owner_id,
                cols.match_method,
                cols.confidence,
                cols.is_primary,
                self.model_class,
            )
            .join(self.model_class, cols.connector_id == self.model_class.id)
            .where(cols.owner_id.in_(owner_ids), cols.user_id == user_id, cols.live)
            .order_by(cols.is_primary.desc(), cols.confidence.desc())
        )
        mapped: dict[UUID, list[MappedRecord[Record]]] = {}
        for owner_id, match_method, confidence, is_primary, row in result.tuples():
            mapped.setdefault(owner_id, []).append(
                MappedRecord(
                    match_method=match_method,
                    confidence=confidence,
                    is_primary=is_primary,
                    record=await self.mapper.to_domain(row),
                )
            )
        return mapped

    # ── the mapping seam ─────────────────────────────────────────────

    async def touch_last_seen(
        self, connector_name: str, record_ids: Sequence[UUID], *, user_id: str
    ) -> None:
        """Stamp ``last_seen_at`` on the live mappings of re-encountered records."""
        await self.mappings.touch_last_seen(connector_name, record_ids, user_id=user_id)

    async def claim_mappings(
        self, rows: Sequence[Mapping[str, object]]
    ) -> MappingAssertion:
        """Map records to canonical entities; the first claimant keeps a record."""
        return await self.mappings.claim_mappings(rows)


__all__ = ["ConnectorRecordRepository", "ConnectorRecordShape"]
