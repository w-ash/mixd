"""Statements that carry a batch of any size.

PostgreSQL allows 65,535 parameters in a statement, so a batch cannot bind one
parameter per value.
"""

from collections.abc import Mapping, Sequence
from typing import cast
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Result,
    TableValuedAlias,
    column,
    func,
    literal,
    select,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import ReturningInsert
from sqlalchemy.sql.elements import SQLCoreOperations


async def insert_rows[*Ts](
    session: AsyncSession,
    stmt: ReturningInsert[*Ts],
    rows: Sequence[Mapping[str, object]],
) -> Result[*Ts]:
    """Insert the rows, in as many multi-row statements as they need.

    SQLAlchemy makes the split, but only for a statement with ``RETURNING``.
    Without one it sends a statement per row.
    """
    # A NULL stays in its row. Without this the ORM omits it, and starts a new
    # statement each time the set of columns changes.
    return await session.execute(stmt, rows, execution_options={"render_nulls": True})


def batch_table(
    name: str,
    columns: Sequence[SQLCoreOperations[object]],
    rows: Sequence[Sequence[object]],
) -> TableValuedAlias:
    """The rows as a table, with one array parameter per column.

    Each column takes its name and type from the one in ``columns``.
    """
    typed = cast("Sequence[ColumnElement[object]]", columns)
    named = [column(str(col.key), col.type) for col in typed]
    arrays = [
        literal([row[index] for row in rows], ARRAY(col.type))
        for index, col in enumerate(named)
    ]
    return func.unnest(*arrays).table_valued(*named).render_derived(name=name)


def in_batch(
    columns: Sequence[SQLCoreOperations[object]],
    rows: Sequence[Sequence[object]],
) -> ColumnElement[bool]:
    """Whether the values of ``columns`` are one of the rows."""
    return tuple_(*columns).in_(select(batch_table("batch", columns, rows)))


def uuid_pairs(
    name: str, key: str, value: str, pairs: Mapping[UUID, UUID]
) -> TableValuedAlias:
    """A mapping of ids as a table with two columns."""
    return batch_table(
        name,
        [column(key, PGUUID()), column(value, PGUUID())],
        list(pairs.items()),
    )
