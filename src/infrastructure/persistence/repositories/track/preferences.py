"""Track repository for preference operations.

Batch-first: all writes and multi-row reads operate on sequences.
Single-item callers pass a one-element list.
"""

from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import delete, func, literal, select
from sqlalchemy.dialects.postgresql import (
    Insert,
    distinct_on,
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
from src.domain.repositories.preference import RatedSortBy, RatedTracks
from src.infrastructure.persistence.database.models import (
    DBTrack,
    DBTrackPreference,
    DBTrackPreferenceEvent,
)
from src.infrastructure.persistence.repositories._shared.values import batch_table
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
        stmt = self._insert(preferences, user_id=user_id)
        refreshed = ("state", "source", "preferred_at", "updated_at")
        await self.session.execute(
            stmt.on_conflict_do_update(
                index_elements=[self.model_class.user_id, self.model_class.track_id],
                set_={name: stmt.excluded[name] for name in refreshed},
            )
        )

    @db_operation("add_first_preferences")
    async def add_first_preferences(
        self, preferences: Sequence[TrackPreference], *, user_id: str
    ) -> set[UUID]:
        """Store the preferences of tracks that have none. Gives those tracks."""
        if not preferences:
            return set()
        stmt = self._insert(preferences, user_id=user_id).on_conflict_do_nothing(
            index_elements=[self.model_class.user_id, self.model_class.track_id]
        )
        return set(
            await self.session.scalars(stmt.returning(self.model_class.track_id))
        )

    def _insert(
        self, preferences: Sequence[TrackPreference], *, user_id: str
    ) -> Insert:
        # Rows lock in this order. A fixed order stops two batches that overlap
        # from deadlocking.
        preferences = sorted(preferences, key=lambda p: p.track_id)
        incoming = batch_table(
            "incoming",
            [
                self.model_class.id,
                self.model_class.track_id,
                self.model_class.state,
                self.model_class.source,
                self.model_class.preferred_at,
            ],
            [
                (p.id, p.track_id, p.state, p.source, p.preferred_at)
                for p in preferences
            ],
        )
        now = datetime.now(UTC)
        return pg_insert(self.model_class).from_select(
            [*incoming.c.keys(), "user_id", "created_at", "updated_at"],
            select(incoming, literal(user_id), literal(now), literal(now)),
            include_defaults=False,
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

    @db_operation("get_last_by_hand")
    async def get_last_by_hand(
        self, track_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, PreferenceEvent]:
        """The last change by hand of each track. A cleared rating is one too."""
        if not track_ids:
            return {}
        event = DBTrackPreferenceEvent
        rows = await self.session.scalars(
            select(event)
            .ext(distinct_on(event.track_id))
            .where(
                event.user_id == user_id,
                event.track_id.in_(track_ids),
                event.source == "manual",
            )
            .order_by(event.track_id, event.created_at.desc(), event.id.desc())
        )
        return {
            row.track_id: await self._event_mapper.to_domain(row) for row in rows.all()
        }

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

    @db_operation("list_rated")
    async def list_rated(
        self,
        states: Collection[PreferenceState],
        *,
        user_id: str,
        sort_by: RatedSortBy,
        limit: int,
    ) -> RatedTracks:
        """List the tracks that have one of these ratings, up to the limit."""
        rated = self.model_class
        stmt = (
            select(rated.track_id, func.count().over())
            .join(DBTrack, DBTrack.id == rated.track_id)
            .where(rated.user_id == user_id, rated.state.in_(states))
            .limit(limit)
        )
        match sort_by:
            case "rated_at_desc":
                stmt = stmt.order_by(rated.preferred_at.desc(), rated.track_id.desc())
            case "rated_at_asc":
                stmt = stmt.order_by(rated.preferred_at, rated.track_id)
            case "played_at_desc":
                stmt = stmt.order_by(
                    DBTrack.last_played_at.desc().nulls_last(), rated.track_id.desc()
                )
            case "title_asc":
                stmt = stmt.order_by(DBTrack.title, rated.track_id)
            case "random":
                stmt = stmt.order_by(func.random())
        rows = await self.session.execute(stmt)
        found = rows.tuples().all()
        return RatedTracks([song for song, _ in found], found[0][1] if found else 0)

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
