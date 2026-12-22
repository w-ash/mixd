"""Track repository for preference operations.

Batch-first: all writes and multi-row reads operate on sequences.
Single-item callers pass a one-element list.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import (
    DateTime,
    String,
    bindparam,
    delete,
    func,
    literal,
    select,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    UUID as PGUUID,
    insert as pg_insert,
)
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.domain.entities.preference import (
    PreferenceEvent,
    PreferenceState,
    TrackPreference,
)
from src.domain.entities.sourced_metadata import MetadataSource
from src.infrastructure.persistence.database.models import (
    DBTrackPreference,
    DBTrackPreferenceEvent,
)
from src.infrastructure.persistence.repositories.base_repo import BaseRepository
from src.infrastructure.persistence.repositories.mappers import SimpleMapperFactory
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

logger = get_logger(__name__)

TrackPreferenceMapper = SimpleMapperFactory.create(
    DBTrackPreference,
    TrackPreference,
)

TrackPreferenceEventMapper = SimpleMapperFactory.create(
    DBTrackPreferenceEvent,
    PreferenceEvent,
)


class TrackPreferenceRepository(BaseRepository[DBTrackPreference, TrackPreference]):
    """Repository for track preference operations."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(
            session=session,
            model_class=DBTrackPreference,
            mapper=TrackPreferenceMapper(),
        )
        self._event_mapper = TrackPreferenceEventMapper()

    @db_operation("get_preferences")
    async def get_preferences(
        self, track_ids: Sequence[UUID], *, user_id: str, for_update: bool = False
    ) -> dict[UUID, TrackPreference]:
        """Get preferences for a set of tracks. Returns {track_id: preference}.

        ``for_update`` locks them in track order until the transaction ends.
        """
        if not track_ids:
            return {}
        stmt = self.select().where(
            self.model_class.track_id.in_(track_ids),
            self.model_class.user_id == user_id,
        )
        if for_update:
            stmt = stmt.order_by(self.model_class.track_id).with_for_update()
        prefs = await self.mapper.map_collection(await self._execute_query(stmt))
        return {p.track_id: p for p in prefs}

    @db_operation("set_preferences")
    async def set_preferences(
        self, preferences: Sequence[TrackPreference], *, user_id: str
    ) -> None:
        """Upsert preferences in one statement. UNIQUE on (user_id, track_id)."""
        if not preferences:
            return
        # Rows lock in this order. A fixed order stops two batches that overlap
        # from deadlocking.
        preferences = sorted(preferences, key=lambda p: p.track_id)
        # One array per column, not one parameter per value: PostgreSQL allows
        # 65535 parameters in a statement, and a full batch needs more.
        incoming = (
            func
            .unnest(
                bindparam("ids", [p.id for p in preferences], ARRAY(PGUUID())),
                bindparam(
                    "track_ids", [p.track_id for p in preferences], ARRAY(PGUUID())
                ),
                bindparam("states", [p.state for p in preferences], ARRAY(String)),
                bindparam("sources", [p.source for p in preferences], ARRAY(String)),
                bindparam(
                    "preferred_ats",
                    [p.preferred_at for p in preferences],
                    ARRAY(DateTime(timezone=True)),
                ),
            )
            .table_valued("id", "track_id", "state", "source", "preferred_at")
            .render_derived(name="incoming")
        )
        now = datetime.now(UTC)
        stmt = pg_insert(self.model_class).from_select(
            [*incoming.c.keys(), "user_id", "created_at", "updated_at"],
            select(incoming, literal(user_id), literal(now), literal(now)),
            include_defaults=False,
        )
        refreshed = ("state", "source", "preferred_at", "updated_at")
        await self.session.execute(
            stmt.on_conflict_do_update(
                index_elements=[self.model_class.user_id, self.model_class.track_id],
                set_={name: stmt.excluded[name] for name in refreshed},
            )
        )

    @db_operation("remove_preferences")
    async def remove_preferences(
        self,
        track_ids: Sequence[UUID],
        *,
        user_id: str,
        source: MetadataSource | None = None,
    ) -> int:
        """Remove preferences for a set of tracks. Returns the count removed."""
        if not track_ids:
            return 0
        where_clauses = [
            self.model_class.track_id.in_(track_ids),
            self.model_class.user_id == user_id,
        ]
        if source is not None:
            where_clauses.append(self.model_class.source == source)
        stmt = (
            delete(self.model_class)
            .where(*where_clauses)
            .returning(self.model_class.id)
        )
        result = await self.session.execute(stmt)
        return len(result.all())

    @db_operation("add_events")
    async def add_events(
        self, events: Sequence[PreferenceEvent], *, user_id: str
    ) -> list[PreferenceEvent]:
        """Append preference change events."""
        if not events:
            return []
        db_events = [
            DBTrackPreferenceEvent(
                id=e.id,
                user_id=user_id,
                track_id=e.track_id,
                old_state=e.old_state,
                new_state=e.new_state,
                source=e.source,
                preferred_at=e.preferred_at,
            )
            for e in events
        ]
        self.session.add_all(db_events)
        await self.session.flush()
        return [await self._event_mapper.to_domain(m) for m in db_events]

    @db_operation("list_by_state")
    async def list_by_state(
        self,
        state: PreferenceState,
        *,
        user_id: str,
        limit: int = 50,
    ) -> list[TrackPreference]:
        """List preferences filtered by state, ordered by preferred_at desc."""
        return await self.find_by(
            [
                self.model_class.state == state,
                self.model_class.user_id == user_id,
            ],
            order_by=("preferred_at", False),  # DESC
            limit=limit,
        )

    @db_operation("count_by_state")
    async def count_by_state(self, *, user_id: str) -> dict[PreferenceState, int]:
        """Count preferences grouped by state."""
        stmt = (
            select(
                self.model_class.state,
                func.count(self.model_class.id),
            )
            .where(self.model_class.user_id == user_id)
            .group_by(self.model_class.state)
        )
        # The state column is a plain string; writers store only PreferenceState
        # values, as the stats repository's identical count also assumes.
        rows = cast(
            list[tuple[PreferenceState, int]],
            (await self.session.execute(stmt)).all(),
        )
        return dict(rows)
