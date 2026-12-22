"""Repository layer for database operations with SQLAlchemy 2.0 best practices."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
import inspect as pyinspect
from typing import Any, Literal, Never, cast, overload
from uuid import UUID

from sqlalchemy import (
    CursorResult,
    Result,
    Row,
    Select,
    func,
    insert,
    inspect,
    literal,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, selectinload
from sqlalchemy.orm.interfaces import ORMOption
from sqlalchemy.sql import ColumnElement

from src.config import get_logger
from src.domain.exceptions import NotFoundError
from src.domain.repositories.errors import (
    is_transient_contention,
    postgres_sqlstate,
)
from src.domain.repositories.keyset import KeysetSort

# Import needed for relationship chains in eager loading
from src.infrastructure.persistence.database.models import DatabaseModel
from src.infrastructure.persistence.repositories._shared.retry_policies import (
    concurrent_session_retry,
)
from src.infrastructure.persistence.repositories.mappers import ModelMapper
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

logger = get_logger(__name__)


def rows_affected(result: Result[tuple[object, ...]]) -> int:
    """Return the DML row count from a session ``execute()`` result.

    ``AsyncSession.execute`` is typed to return ``Result``, whose stubs do not
    expose ``.rowcount`` — but a DELETE/UPDATE/INSERT produces a ``CursorResult``
    at runtime, which does. Casting to ``CursorResult[object]`` (not ``[Any]``)
    narrows it cleanly under ``reportAny``/``reportExplicitAny``. Single source of
    truth for every rowcount read across the repository layer.
    """
    return cast(CursorResult[object], result).rowcount


class BaseRepository[TDBModel: DatabaseModel, TDomainModel]:
    """Base repository for database operations with SQLAlchemy 2.0 best practices."""

    session: AsyncSession
    model_class: type[TDBModel]
    mapper: ModelMapper[TDBModel, TDomainModel]

    def __init__(
        self,
        session: AsyncSession,
        model_class: type[TDBModel],
        mapper: ModelMapper[TDBModel, TDomainModel],
    ) -> None:
        """Initialize repository with session and model mappings."""
        self.session = session
        self.model_class = model_class
        self.mapper = mapper

    # -------------------------------------------------------------------------
    # RELATIONSHIP UTILITIES
    # -------------------------------------------------------------------------

    def _build_relationship_options(
        self,
        rel_items: Sequence[str | ORMOption],
        skip_nested: bool = True,
    ) -> list[ORMOption]:
        """Build selectinload options from relationship specifications.

        This utility builds a list of selectinload options for use with session.get()
        or query options, handling both string names and existing selectinload objects.

        Args:
            rel_items: List of relationship specifications (strings or selectinload objects)
            skip_nested: If True, skip relationships with dots in their names (default: True)

        Returns:
            List of ORMOption instances ready for SQLAlchemy session.get(options=...)
        """
        options: list[ORMOption] = []
        for rel_item in rel_items:
            if isinstance(rel_item, str):
                rel_name = rel_item
                # Skip nested relationships if requested
                if skip_nested and "." in rel_name:
                    continue

                # Only add relationships that actually exist on this model class
                if (
                    hasattr(self.model_class, rel_name)
                    and rel_name in inspect(self.model_class).relationships
                ):
                    options.append(selectinload(getattr(self.model_class, rel_name)))  # pyright: ignore[reportAny]  # SQLAlchemy column reflection
            else:
                # It's already a selectinload option, pass it through unchanged
                options.append(rel_item)
        return options

    # -------------------------------------------------------------------------
    # SELECT STATEMENT BUILDERS
    # -------------------------------------------------------------------------

    def select(self) -> Select[TDBModel]:
        """Create a select statement for this repository's records."""
        return select(self.model_class)

    def select_by_id(self, id_: UUID) -> Select[TDBModel]:
        """Create select statement for a record by ID."""
        return select(self.model_class).where(self.model_class.id == id_)

    def select_by_ids(self, ids: list[UUID]) -> Select[TDBModel]:
        """Create select statement for multiple records by ID."""
        if not ids:
            # Return empty result statement
            return select(self.model_class).where(func.false())
        return select(self.model_class).where(self.model_class.id.in_(ids))

    def with_relationship(
        self,
        stmt: Select[TDBModel],
        *relationships: str | InstrumentedAttribute[Any] | ORMOption,  # pyright: ignore[reportExplicitAny]  # InstrumentedAttribute is generic over column type
    ) -> Select[TDBModel]:
        """Add relationship loading options to select statement.

        Supports SQLAlchemy 2.1 best practices with mixed types:
        - str: Simple relationship name (e.g., "mappings")
        - InstrumentedAttribute: Direct SQLAlchemy attribute
        - selectinload objects: Pre-constructed loader options
        """
        options: list[ORMOption] = []
        for rel in relationships:
            if isinstance(rel, str):
                # Simple string relationship name
                options.append(selectinload(getattr(self.model_class, rel)))  # pyright: ignore[reportAny]  # SQLAlchemy column reflection
            elif isinstance(rel, ORMOption):
                # Pre-constructed SQLAlchemy loader option (selectinload, joinedload, etc.)
                options.append(rel)
            else:
                # InstrumentedAttribute - wrap in selectinload
                options.append(selectinload(rel))
        return stmt.options(*options)

    def with_default_relationships(self, stmt: Select[TDBModel]) -> Select[TDBModel]:
        """Add default relationships for this model."""
        rels = self.mapper.get_default_relationships()
        if not rels:
            return stmt
        return self.with_relationship(stmt, *rels)

    def _apply_conditions[*Ts](
        self,
        stmt: Select[*Ts],
        conditions: Mapping[str, object] | Sequence[ColumnElement[bool]],
    ) -> Select[*Ts]:
        """Apply WHERE conditions to a statement.

        Accepts either a ``{field: value}`` mapping (string-keyed equality) or a
        sequence of pre-built column expressions. This is the single home for
        string-keyed column reflection (``getattr`` on the mapped class) — the
        one place that suppression lives. Callers that already hold
        ``ColumnElement`` expressions should pass the sequence form.
        """
        if isinstance(conditions, Mapping):
            for field, value in conditions.items():
                stmt = stmt.where(getattr(self.model_class, field) == value)  # pyright: ignore[reportAny]  # SQLAlchemy column reflection
            return stmt
        for condition in conditions:
            stmt = stmt.where(condition)
        return stmt

    def sort_column(
        self, sort: KeysetSort, column: ColumnElement[object] | None = None
    ) -> ColumnElement[object]:
        """Give the column that ``sort`` orders by.

        ``column`` is the expression for a sort that the model does not store.
        Without it, the column is the model attribute that ``sort`` names.
        """
        col: ColumnElement[object] = (
            column if column is not None else getattr(self.model_class, sort.column)
        )
        return col

    def _apply_sort_and_page[*Ts](
        self,
        stmt: Select[TDBModel, *Ts],
        *,
        sort: KeysetSort,
        limit: int,
        offset: int = 0,
        after_value: object = None,
        after_id: UUID | None = None,
        column: ColumnElement[object] | None = None,
    ) -> Select[TDBModel, *Ts]:
        """Apply ORDER BY, keyset/offset pagination, and LIMIT to ``stmt``.

        ``stmt`` selects the model first; columns after it pass through.
        ``sort`` is a domain declaration, never a request string, so resolving
        its column by name is safe; the unit suite checks every declared column
        exists on its model. A sort whose column is *not* on the model — an
        artist listing ordered by its track count — passes the expression as
        ``column`` instead, and the repository that owns the expression is the
        one that resolves the declared name to it. Keyset seeking engages
        whenever ``after_id`` is present; a None ``after_value`` with a
        nullable sort column means the cursor sits in the NULL tail. No cursor
        falls back to OFFSET. The tie-breaker is always ``id``.
        """
        col = self.sort_column(sort, column)
        nullable = sort.nullable
        desc = sort.desc
        id_col = self.model_class.id

        # For a nullable column the NULL-ness leads the sort key as an explicit
        # boolean running in the *same* direction as the column, rather than
        # riding along as a NULLS LAST modifier. Same row order either way, but
        # it keeps the keyset seek a single row comparison: the readable form,
        # ``(col, id) </> (v, i) OR col IS NULL``, is correct and unseekable —
        # the OR demotes the comparison from an Index Cond to a Filter, so a
        # deep page rescans the user's whole range (measured: 47k buffers vs 52)
        # instead of seeking. ``col IS NULL`` ascending and ``col IS NOT NULL``
        # descending both put NULLs last, and both leave every key in the tuple
        # pointing the same way, which is what makes the comparison indexable.
        null_key = (col.isnot(None) if desc else col.is_(None)) if nullable else None

        # A NULL cursor value on a NOT NULL column is malformed — offset instead.
        use_keyset = after_id is not None and (after_value is not None or nullable)
        if use_keyset:
            if after_value is None:
                # Inside the NULL tail only the id tiebreaker advances.
                stmt = stmt.where(
                    col.is_(None),
                    id_col < after_id if desc else id_col > after_id,
                )
            else:
                # A non-NULL cursor sits in the non-NULL run, so its null_key is
                # False ascending (``IS NULL``) and True descending (``IS NOT
                # NULL``) — which is exactly ``desc``.
                keys = (
                    tuple_(null_key, col, id_col)
                    if null_key is not None
                    else tuple_(col, id_col)
                )
                cursor = (
                    tuple_(literal(desc), literal(after_value), literal(after_id))
                    if null_key is not None
                    else tuple_(literal(after_value), literal(after_id))
                )
                stmt = stmt.where(keys < cursor if desc else keys > cursor)
        elif offset:
            stmt = stmt.offset(offset)

        ordering = (col.desc(), id_col.desc()) if desc else (col.asc(), id_col.asc())
        if null_key is not None:
            leading = null_key.desc() if desc else null_key.asc()
            return stmt.order_by(leading, *ordering).limit(limit)
        return stmt.order_by(*ordering).limit(limit)

    async def _fetch_page_tuples[*Ts](
        self,
        stmt: Select[TDBModel, *Ts],
        *,
        sort: KeysetSort,
        limit: int,
        offset: int = 0,
        after_value: object = None,
        after_id: UUID | None = None,
        column: ColumnElement[object] | None = None,
    ) -> tuple[list[Row[TDBModel, *Ts]], bool]:
        """Fetch one page of ``stmt`` rows and whether a further row exists.

        Probes ``limit + 1`` rows, so the last page is known without a second
        query. This is the one home of the probe arithmetic. Use it directly
        when ``stmt`` selects columns after the model, such as the sort value
        that the next-page cursor reads.
        """
        stmt = self._apply_sort_and_page(
            stmt,
            sort=sort,
            limit=limit + 1,
            offset=offset,
            after_value=after_value,
            after_id=after_id,
            column=column,
        )
        rows = list((await self.session.execute(stmt)).all())
        page = rows[:limit]
        return page, len(rows) > limit and bool(page)

    async def _fetch_page(
        self,
        stmt: Select[TDBModel],
        *,
        sort: KeysetSort,
        limit: int,
        offset: int = 0,
        after_value: object = None,
        after_id: UUID | None = None,
    ) -> tuple[list[TDBModel], tuple[object, UUID] | None]:
        """Fetch one page of ``stmt`` under ``sort`` and the key to the next.

        The next-page key is the trimmed page's last ``(sort value, id)`` when
        the probe row exists, else None — an exactly-full last page emits no
        key, and so does an empty page (``limit=0`` fetches only the probe
        row). Loader options already on ``stmt`` are kept.
        """
        rows, has_more = await self._fetch_page_tuples(
            stmt,
            sort=sort,
            limit=limit,
            offset=offset,
            after_value=after_value,
            after_id=after_id,
        )
        page = [row[0] for row in rows]
        if not has_more:
            return page, None
        last = page[-1]
        next_value = cast("object", getattr(last, sort.column))
        return page, (next_value, last.id)

    def count(
        self,
        conditions: Mapping[str, object] | Sequence[ColumnElement[bool]] | None = None,
    ) -> Select[int]:
        """Create a count statement for records matching conditions."""
        stmt = select(func.count(self.model_class.id))
        if conditions is not None:
            stmt = self._apply_conditions(stmt, conditions)
        return stmt

    # -------------------------------------------------------------------------
    # DIRECT DATABASE OPERATIONS (non-decorated helpers)
    # -------------------------------------------------------------------------

    async def _execute_query(
        self,
        stmt: Select[TDBModel],
    ) -> list[TDBModel]:
        """Execute a query and return all results directly."""
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def _execute_query_one(
        self,
        stmt: Select[TDBModel],
    ) -> TDBModel | None:
        """Execute a query and return the first result directly."""
        result = await self.session.execute(stmt)
        return (
            result.scalar_one_or_none()
        )  # Use scalar_one_or_none for cleaner handling

    # -------------------------------------------------------------------------
    # DECORATED DATABASE OPERATIONS
    # -------------------------------------------------------------------------

    @db_operation("execute_select_one")
    async def execute_select_one(
        self,
        stmt: Select[TDBModel],
    ) -> TDBModel | None:
        """Execute select and return first result.

        Wrapped in the shared ``concurrent_session_retry`` policy: if another
        coroutine had this ``AsyncSession`` mid-flight, the query is retried once
        after a short pause. Anything else fails fast on the first attempt.
        """
        return await concurrent_session_retry()(self._execute_query_one, stmt)

    # -------------------------------------------------------------------------
    # CORE CRUD OPERATIONS
    # -------------------------------------------------------------------------

    @db_operation("get_by_id")
    async def get_by_id(
        self,
        id_: UUID,
        load_relationships: list[str] | None = None,
    ) -> TDomainModel:
        """Get entity by ID - degenerate case of batch operation."""
        # Single operations are just batch([single_item]) - batch-first principle
        results = await self.get_by_ids([id_], load_relationships)

        if not results:
            raise NotFoundError(f"Entity with ID {id_} not found")

        return results[0]

    @db_operation("get_by_ids")
    async def get_by_ids(
        self,
        ids: list[UUID],
        load_relationships: Sequence[str | ORMOption] | None = None,
    ) -> list[TDomainModel]:
        """Get multiple entities by IDs - batch-first primary implementation."""
        if not ids:
            return []

        stmt = self.select_by_ids(ids)

        if load_relationships:
            stmt = self.with_relationship(stmt, *load_relationships)
        else:
            stmt = self.with_default_relationships(stmt)

        db_entities = await self._execute_query(stmt)

        domain_models: list[TDomainModel] = []
        for db_entity in db_entities:
            if not db_entity:
                continue

            domain_model = await self.mapper.to_domain(db_entity)

            if domain_model:
                domain_models.append(domain_model)

        return domain_models

    @db_operation("find_by")
    async def find_by(
        self,
        conditions: Sequence[ColumnElement[bool]],
        load_relationships: list[str] | None = None,
        limit: int | None = None,
        order_by: tuple[str, bool] | None = None,
    ) -> list[TDomainModel]:
        """Find entities matching the given column expressions."""
        stmt = self._apply_conditions(select(self.model_class), conditions)

        # Apply relationship loading via _build_relationship_options which
        # handles both string names and pre-built selectinload chains.
        rel_specs: Sequence[str | ORMOption] = (
            load_relationships
            if load_relationships is not None
            else self.mapper.get_default_relationships()
        )
        if rel_specs:
            stmt = stmt.options(*self._build_relationship_options(rel_specs))

        # Apply ordering if specified
        if order_by:
            field, ascending = order_by
            column = getattr(self.model_class, field)  # pyright: ignore[reportAny]  # SQLAlchemy column reflection
            stmt = stmt.order_by(column if ascending else column.desc())  # pyright: ignore[reportAny]  # SQLAlchemy column reflection

        # Apply limit
        if limit is not None:
            stmt = stmt.limit(limit)

        # Execute query directly
        db_entities = await self._execute_query(stmt)

        # Use the mapper's map_collection method
        return await self.mapper.map_collection(db_entities)

    @db_operation("find_one_by")
    async def find_one_by(
        self,
        conditions: Mapping[str, object] | Sequence[ColumnElement[bool]],
        load_relationships: list[str] | None = None,
    ) -> TDomainModel | None:
        """Find a single entity matching conditions or None if not found."""
        # For direct ID lookups, use session.get instead of query
        if (
            isinstance(conditions, Mapping)
            and len(conditions) == 1
            and "id" in conditions
        ):
            # Use session.get with explicit eager loading for better performance.
            # _build_relationship_options handles both string names and pre-built chains.
            id_rel_specs: Sequence[str | ORMOption] = (
                load_relationships
                if load_relationships is not None
                else self.mapper.get_default_relationships()
            )
            db_entity = await self.session.get(
                self.model_class,
                conditions["id"],
                options=self._build_relationship_options(id_rel_specs),
            )

            if not db_entity:
                return None

            return await self.mapper.to_domain(db_entity)

        # For other conditions, use a query
        stmt = self._apply_conditions(select(self.model_class), conditions)

        # Load relationships via _build_relationship_options which handles
        # both string names and pre-built selectinload chains.
        rel_specs: Sequence[str | ORMOption] = (
            load_relationships
            if load_relationships is not None
            else self.mapper.get_default_relationships()
        )
        rel_options = self._build_relationship_options(rel_specs)
        if rel_options:
            stmt = stmt.options(*rel_options)

        # Limit to one result and execute
        stmt = stmt.limit(1)
        result = await self.session.execute(stmt)
        db_entity = result.scalar_one_or_none()

        if not db_entity:
            return None

        return await self.mapper.to_domain(db_entity)

    @db_operation("update")
    async def update(
        self,
        id_: UUID,
        updates: Mapping[str, object] | TDomainModel,
    ) -> TDomainModel:
        """Update entity using UPDATE ... RETURNING with optimized relationship loading.

        Uses identity map pattern for efficient relationship loading instead of
        session.refresh(), reducing queries while maintaining UoW semantics.
        """
        # Get values to update
        if isinstance(updates, Mapping):
            values: dict[str, object] = {**updates}
            if "updated_at" not in values:
                values["updated_at"] = datetime.now(UTC)
        else:
            # Convert domain model to db model
            update_db = self.mapper.to_db(updates)

            # Get a list of column names from the model class
            columns = [c.key for c in inspect(self.model_class).columns]

            # Only include attributes that are actual columns in the table
            values = {
                k: getattr(update_db, k)
                for k in columns
                if hasattr(update_db, k)
                and getattr(update_db, k) is not None
                and k != "id"
            }
            values["updated_at"] = datetime.now(UTC)

        # Execute update with RETURNING
        stmt = (
            update(self.model_class)
            .where(self.model_class.id == id_)
            .values(**values)
            .returning(self.model_class)
        )

        result = await self.session.execute(stmt)
        updated_entity = result.scalar_one_or_none()

        if not updated_entity:
            raise NotFoundError(f"Entity with ID {id_} not found or already deleted")

        # Load relationships efficiently via identity map
        await self._load_relationships_via_identity_map([updated_entity])

        return await self.mapper.to_domain(updated_entity)

    # -------------------------------------------------------------------------
    # RELATIONSHIP LOADING OPTIMIZATION
    # -------------------------------------------------------------------------
    async def _load_relationships_via_identity_map(
        self,
        db_entities: list[TDBModel],
        relationships: Sequence[str | ORMOption] | None = None,
    ) -> None:
        """Load relationships using selectinload + identity map pattern.

        CRITICAL: This leverages SQLAlchemy's identity map to return
        THE SAME object instances but with relationships populated.
        Works across repository boundaries in Unit of Work.

        This optimization reduces queries from O(N*R) to O(1+R) where:
        - N = number of entities
        - R = number of relationships

        For 100 entities with 3 relationships:
        - Before: 401 queries (1 + 100 + 300)
        - After: 5 queries (1 + 1 + 3)

        See tests:
        - tests/unit/infrastructure/persistence/test_identity_map_behavior.py
        - tests/unit/infrastructure/persistence/test_bulk_uow_patterns.py

        Args:
            db_entities: List of database entities already in session
            relationships: The loaders to run. Default: the mapper defaults.

        Returns:
            None (mutates entities via identity map)
        """
        loaders = (
            self.mapper.get_default_relationships()
            if relationships is None
            else relationships
        )
        # Early return if no entities or no relationships to load
        if not db_entities or not loaders:
            return

        entity_ids = [e.id for e in db_entities]
        if not entity_ids:
            return

        # populate_existing: an instance still held in the session keeps the
        # collections it loaded before the write, and the reload replaces them
        # with what the database holds now.
        stmt = (
            select(self.model_class)
            .where(self.model_class.id.in_(entity_ids))
            .execution_options(populate_existing=True)
        )
        stmt = self.with_relationship(stmt, *loaders)

        # Execute - SQLAlchemy populates relationships on original objects
        _ = await self.session.execute(stmt)

    # -------------------------------------------------------------------------
    # TRANSACTION MANAGEMENT
    # -------------------------------------------------------------------------

    @db_operation("transaction")
    async def execute_transaction[T](
        self,
        operation: Callable[[], T | Awaitable[T]],
    ) -> T:
        """Execute operation within a transaction. Returns operation result.

        ``operation`` can be sync or async — pyright cannot narrow the union
        return type after ``inspect.iscoroutinefunction``, so the awaited
        results are cast back to T explicitly.
        """
        # Start a savepoint (nested transaction)
        async with self.session.begin_nested():
            if pyinspect.iscoroutinefunction(operation):
                # If it's an async function, await it directly
                return cast(T, await operation())

            # For non-async functions, we need to handle both regular and awaitable returns
            result = operation()

            # Use is_coroutine instead of is_awaitable for better Pylance compatibility
            if asyncio.iscoroutine(result):
                return cast(T, await result)

            # If it's not a coroutine, it must be T directly
            return cast(T, result)

    # -------------------------------------------------------------------------
    # GET OR CREATE PATTERN
    # -------------------------------------------------------------------------

    @db_operation("upsert")
    async def upsert(
        self,
        lookup_attrs: Mapping[str, object],
        create_attrs: Mapping[str, object] | None = None,
        *,
        merge_cols: Sequence[str] = (),
    ) -> TDomainModel:
        """Upsert an entity using a two-phase approach to avoid implicit IO and greenlet issues.

        ``merge_cols`` means what it does on :meth:`bulk_upsert`.

        This implementation follows SQLAlchemy 2.0 best practices for async by:
        1. Using a two-phase approach to avoid complex lazy loading chains
        2. Using explicit eager loading with selectinload for relationships
        3. Using session.get with options for fetching entities with relationships
        4. Never relying on implicit lazy loading of relationships
        """
        # Combine lookup and create attributes for the insert operation
        insert_values: dict[str, object] = dict(lookup_attrs)
        if create_attrs:
            insert_values.update(create_attrs)

        # Add timestamps
        now = datetime.now(UTC)
        if "created_at" not in insert_values:
            insert_values["created_at"] = now
        if "updated_at" not in insert_values:
            insert_values["updated_at"] = now

        try:
            return await self._upsert_two_phase(
                lookup_attrs, insert_values, now, merge_cols
            )
        except Exception as e:
            logger.error(f"Upsert error: {e}")
            raise

    async def _upsert_two_phase(
        self,
        lookup_attrs: Mapping[str, object],
        insert_values: dict[str, object],
        now: datetime,
        merge_cols: Sequence[str],
    ) -> TDomainModel:
        """Find-then-update-or-insert body for :meth:`upsert`.

        Uses a two-phase approach (lookup ID, then update or insert by ID) to
        avoid complex lazy loading chains that cause greenlet issues.
        """

        def _raise_update_retrieval_error() -> Never:
            raise ValueError("Failed to retrieve entity after update")

        def _raise_create_retrieval_error() -> Never:
            raise ValueError("Failed to retrieve entity after create")

        # Phase 1: Try to find existing entity with lookup attributes
        # This avoids the complex lazy loading chains that cause greenlet issues
        lookup_query = select(self.model_class.id)

        # Add lookup conditions
        lookup_query = self._apply_conditions(lookup_query, lookup_attrs)

        # Execute query to get ID only
        result = await self.session.execute(lookup_query)
        existing_id = result.scalar_one_or_none()

        if existing_id:
            # Entity exists, update it by ID
            # ``id`` is excluded alongside ``created_at``: callers pass a
            # freshly generated primary key in ``insert_values`` (it is the id
            # the row would get if this were an insert), and letting it through
            # here *renumbers the row that was just found* — every reference to
            # it dangles and the follow-up fetch by the old id finds nothing.
            table = self.model_class.__table__
            update_values = {
                k: table.c[k].concat(v) if k in merge_cols else v
                for k, v in insert_values.items()
                if k not in {"created_at", "id"} and k not in lookup_attrs
            }
            update_values["updated_at"] = now  # Always update timestamp

            # Execute update
            _ = await self.session.execute(
                update(self.model_class)
                .where(self.model_class.id == existing_id)
                .values(**update_values)
            )

            # Fetch updated entity with basic eager loading of direct relationships only
            options = self._build_relationship_options(
                self.mapper.get_default_relationships()
            )

            # Use session.get with eager loading - this is the recommended pattern
            # for safely loading entities in an async context
            db_entity = await self.session.get(
                self.model_class, existing_id, options=options
            )

            # Convert to domain model
            if db_entity is None:
                _raise_update_retrieval_error()
            return await self.mapper.to_domain(db_entity)
        # Phase 2: Entity doesn't exist, create it. Deliberately not ON
        # CONFLICT: a row can claim several unique constraints at once while ON
        # CONFLICT arbitrates only one, and blocking on a contended index is
        # inherent either way. Contention is handled by savepoint-owning
        # callers (see domain.repositories.errors).
        stmt = (
            insert(self.model_class)
            .values(**insert_values)
            .returning(self.model_class.id)
        )
        result = await self.session.execute(stmt)
        new_id = result.scalar_one()

        # Fetch newly created entity with basic eager loading of direct relationships only
        options = self._build_relationship_options(
            self.mapper.get_default_relationships()
        )

        # Use session.get with eager loading for all needed relationships
        db_entity = await self.session.get(self.model_class, new_id, options=options)

        # Convert to domain model
        if db_entity is None:
            _raise_create_retrieval_error()
        return await self.mapper.to_domain(db_entity)

    @staticmethod
    def _deduplicate_batch(
        entities: list[dict[str, object]],
        keys: list[str],
        *,
        label: str = "batch",
    ) -> list[dict[str, object]]:
        """Remove intra-batch duplicates, keeping the last occurrence per key.

        PostgreSQL INSERT ... ON CONFLICT cannot affect the same row twice in
        one statement — duplicates cause CardinalityViolation. This deduplicates
        on the Python side before sending to the database.
        """
        seen: dict[tuple[object, ...], int] = {}
        for idx, entity in enumerate(entities):
            key = tuple(entity.get(k) for k in keys)
            seen[key] = idx

        if len(seen) < len(entities):
            original_count = len(entities)
            entities = [entities[i] for i in sorted(seen.values())]
            logger.info(
                f"Deduplicated {label}: {original_count} → {len(entities)}",
                keys=keys,
            )
        return entities

    def _column_values(self, entity: TDomainModel) -> dict[str, object]:
        """The column values that the mapper's ``to_db`` sets for ``entity``."""
        columns = self.model_class.__table__.c
        values = cast("dict[str, object]", vars(self.mapper.to_db(entity)))
        return {name: value for name, value in values.items() if name in columns}

    def _add_timestamps(self, entities: list[dict[str, object]]) -> None:
        """Add created_at / updated_at to entities missing them.

        Only for columns the model actually declares. Nearly every table
        inherits both from ``TimestampMixin``, but an append-only log whose
        time is its own domain concept (``resolution_events.recorded_at``)
        carries neither — and an INSERT naming a column that does not exist
        fails at compile time, not with a helpful error.
        """
        columns = self.model_class.__table__.columns
        stamped = [name for name in ("created_at", "updated_at") if name in columns]
        if not stamped:
            return
        now = datetime.now(UTC)
        for entity in entities:
            for name in stamped:
                if name not in entity:
                    entity[name] = now

    @db_operation("bulk_insert_ignore_conflicts")
    async def bulk_insert_ignore_conflicts(
        self,
        entities: list[dict[str, object]],
        conflict_keys: list[str],
    ) -> int:
        """Bulk INSERT ... ON CONFLICT DO NOTHING.

        Inserts rows and silently skips any that violate the unique constraint
        identified by ``conflict_keys``. Returns the number of rows actually
        inserted, counted via ``RETURNING id`` — DO NOTHING only returns rows
        it inserted. ``rowcount`` is NOT used here: psycopg3 reports ``-1`` for
        compiled multi-VALUES inserts, so conflict-skip counts came back wrong.

        Unlike ``bulk_upsert``, this never updates existing rows — it's
        appropriate for append-only data like play history where duplicates
        should simply be ignored.
        """
        if not entities:
            return 0

        entities = self._deduplicate_batch(
            entities, conflict_keys, label="bulk_insert_ignore_conflicts"
        )
        self._add_timestamps(entities)

        async with self.session.begin_nested():
            stmt = (
                pg_insert(self.model_class)
                .values(entities)
                .on_conflict_do_nothing(
                    index_elements=[
                        getattr(self.model_class, k) for k in conflict_keys
                    ],
                )
                .returning(self.model_class.id)
            )
            result = await self.session.execute(stmt)
            return len(result.scalars().all())

    @overload
    async def bulk_upsert(
        self,
        entities: list[dict[str, object]],
        lookup_keys: list[str],
        return_models: Literal[True] = ...,
        index_where: ColumnElement[bool] | None = ...,
        update_where: ColumnElement[bool] | None = ...,
        keep_when_null: Sequence[str] = ...,
        merge_cols: Sequence[str] = ...,
    ) -> list[TDomainModel]: ...

    @overload
    async def bulk_upsert(
        self,
        entities: list[dict[str, object]],
        lookup_keys: list[str],
        return_models: Literal[False],
        index_where: ColumnElement[bool] | None = ...,
        update_where: ColumnElement[bool] | None = ...,
        keep_when_null: Sequence[str] = ...,
        merge_cols: Sequence[str] = ...,
    ) -> int: ...

    @db_operation("bulk_upsert")
    async def bulk_upsert(
        self,
        entities: list[dict[str, object]],
        lookup_keys: list[str],
        return_models: bool = True,
        index_where: ColumnElement[bool] | None = None,
        update_where: ColumnElement[bool] | None = None,
        keep_when_null: Sequence[str] = (),
        merge_cols: Sequence[str] = (),
    ) -> list[TDomainModel] | int:
        """Perform bulk upsert via PostgreSQL ON CONFLICT.

        Uses SQLAlchemy 2.0 INSERT ... ON CONFLICT with RETURNING clause,
        followed by efficient relationship loading via identity map pattern.
        A conflicting row keeps its ``created_at``; every other submitted
        column, ``updated_at`` included, takes the incoming value.

        Performance: O(1+R) queries regardless of entity count, where R is
        the number of relationships. For 100 entities with 3 relationships:
        - This implementation: 5 queries
        - Naive approach: 401 queries (80x improvement)

        Args:
            entities: List of dictionaries with entity attributes
            lookup_keys: Keys to use for looking up existing entities
            return_models: Whether to return domain models or count
            index_where: Predicate of a *partial* unique index. PostgreSQL will
                not infer a partial index from its columns alone, so a table
                whose uniqueness is partial (``resolution_negatives``) has to
                restate the predicate here or every conflict raises 23505 and
                the batch silently degrades to the per-row fallback.
            update_where: Predicate on the DO UPDATE action — the conflicting
                row is refreshed only if it satisfies this. Rows that fail it
                are left exactly as they are and are *not* returned, so a
                caller with a terminal state to protect (``match_reviews``: a
                row the user already accepted or rejected must not be reopened)
                can express that without hand-rolling the statement and losing
                the savepoint below.
            keep_when_null: Columns a conflicting row keeps when the incoming
                value is NULL.
            merge_cols: JSONB object columns where the incoming keys are laid
                over the ones a conflicting row has.

        Returns:
            List of domain models, or the count of rows actually written —
            which, with ``update_where``, is smaller than ``len(entities)``.
        """
        if not entities:
            return [] if return_models else 0

        entities = self._deduplicate_batch(entities, lookup_keys, label="bulk_upsert")
        self._add_timestamps(entities)

        try:
            return await self._bulk_upsert_in_savepoint(
                entities,
                lookup_keys,
                return_models,
                index_where,
                update_where,
                keep_when_null,
                merge_cols,
            )
        except Exception as e:
            # The fallback isolates a bad row. Contention is not a bad row —
            # per-row retries would re-block N x lock_timeout and write nothing
            # — so re-raise for the savepoint-owning caller, who owns the retry.
            if is_transient_contention(e):
                logger.warning(
                    "Bulk upsert hit transient contention; re-raising instead "
                    "of per-row fallback",
                    sqlstate=postgres_sqlstate(e),
                    entity_count=len(entities),
                )
                raise
            logger.warning(
                f"Bulk upsert failed, falling back to individual upserts: {e}",
                entity_count=len(entities),
            )

            # Savepoint was auto-rolled-back by begin_nested() context manager.
            # Session is still usable — proceed with individual upserts.
            results: list[TDomainModel] = []
            count = 0

            for entity_dict in entities:
                lookup_dict = {
                    k: entity_dict[k] for k in lookup_keys if k in entity_dict
                }
                create_dict = {
                    k: v
                    for k, v in entity_dict.items()
                    if k not in lookup_keys
                    and (v is not None or k not in keep_when_null)
                }

                # ``upsert`` is a find-then-write, so it cannot express the DO
                # UPDATE predicate the batch statement carries. Ask the database
                # the same question first: if a row exists that *fails* the
                # predicate, the batch would have skipped it, and writing it
                # here would resurrect exactly the terminal state
                # ``update_where`` exists to protect.
                if update_where is not None and await self._conflict_row_is_locked(
                    lookup_dict, update_where
                ):
                    continue

                try:
                    # Savepoint per row: the fallback exists because the batch
                    # already hit a constraint, so a second violation here is
                    # likely — and an unwrapped 23505 aborts the *caller's*
                    # whole transaction, turning one bad row into a lost import.
                    async with self.session.begin_nested():
                        entity = await self.upsert(
                            lookup_dict, create_dict, merge_cols=merge_cols
                        )
                    count += 1
                    if return_models:
                        results.append(entity)
                except Exception as individual_err:
                    logger.error(
                        f"Individual upsert also failed: {individual_err}",
                        lookup_keys=lookup_dict,
                    )

            return results if return_models else count

    async def _conflict_row_is_locked(
        self,
        lookup_dict: dict[str, object],
        update_where: ColumnElement[bool],
    ) -> bool:
        """Does a row exist on this key that the DO UPDATE predicate excludes?

        Evaluated in SQL rather than Python: ``update_where`` is a SQLAlchemy
        expression over the model, and the database is the only thing that
        agrees with the batch statement about what it means.
        """
        stmt = (
            self
            ._apply_conditions(select(self.model_class.id), lookup_dict)
            .where(~update_where)
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def _bulk_upsert_in_savepoint(
        self,
        entities: list[dict[str, object]],
        lookup_keys: list[str],
        return_models: bool,
        index_where: ColumnElement[bool] | None = None,
        update_where: ColumnElement[bool] | None = None,
        keep_when_null: Sequence[str] = (),
        merge_cols: Sequence[str] = (),
    ) -> list[TDomainModel] | int:
        """Run the bulk ON CONFLICT upsert inside a savepoint.

        Wrap in savepoint so a failure only rolls back this INSERT, not the
        entire transaction (bulk_upsert may be called multiple times within a
        larger UoW operation).
        """
        async with self.session.begin_nested():
            # PostgreSQL bulk upsert via ON CONFLICT
            stmt = pg_insert(self.model_class).values(entities)

            # Columns the DO UPDATE refreshes: everything submitted except the
            # lookup keys, ``id`` and ``created_at``. The batch stamps
            # ``created_at`` for the INSERT arm, and letting it through here
            # would restamp every conflicting row on each re-encounter — the
            # single-row ``upsert`` excludes it for the same reason, and a
            # queue ordered by creation age (``match_reviews``) depends on it
            # holding still. ``updated_at`` still moves.
            all_keys: set[str] = set()
            for entity in entities:
                all_keys.update(entity.keys())
            update_keys = all_keys - set(lookup_keys) - {"id", "created_at"}

            # Create update_dict using the excluded values
            stored = self.model_class.__table__.c
            update_dict: dict[str, object] = {
                key: getattr(stmt.excluded, key)
                for key in update_keys
                if hasattr(stmt.excluded, key)
            }
            for key in update_dict.keys() & set(keep_when_null):
                update_dict[key] = func.coalesce(stmt.excluded[key], stored[key])
            for key in update_dict.keys() & set(merge_cols):
                update_dict[key] = stored[key].concat(stmt.excluded[key])

            # Add the ON CONFLICT clause. ``index_where`` is passed through
            # verbatim — omitting it on a partial index means PostgreSQL cannot
            # infer an arbiter and raises instead of updating.
            stmt = stmt.on_conflict_do_update(
                index_elements=[getattr(self.model_class, k) for k in lookup_keys],
                index_where=index_where,
                set_=update_dict,
                where=update_where,
            )

            # Add RETURNING clause if needed
            if return_models:
                stmt = stmt.returning(self.model_class)
            elif update_where is not None:
                # A conditional DO UPDATE skips rows failing the predicate, so
                # the submitted count is no longer the written count and the
                # caller has to be told the truth about what it changed.
                stmt = stmt.returning(self.model_class.id)

            # Execute the statement
            result = await self.session.execute(stmt)

            if return_models:
                db_entities = list(result.scalars().all())

                # Load relationships efficiently via identity map
                await self._load_relationships_via_identity_map(db_entities)

                return await self.mapper.map_collection(db_entities)
            if update_where is not None:
                return len(result.scalars().all())
            return len(entities)
