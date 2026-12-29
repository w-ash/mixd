"""Track repository for like operations.

A like is a presence row for ``(user_id, track_id, service)``. Liking is an upsert,
unliking is a delete, and every read is a presence check.
"""

from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, String, delete, exists, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.domain.entities import TrackLike
from src.domain.entities.track import UNKNOWN_ARTIST
from src.infrastructure.persistence.database.live_rows import live_only
from src.infrastructure.persistence.database.models import (
    DBResolutionNegative,
    DBTrack,
    DBTrackLike,
    DBTrackMapping,
)
from src.infrastructure.persistence.repositories._shared.values import in_batch
from src.infrastructure.persistence.repositories.base_repo import (
    BaseRepository,
    rows_affected,
)
from src.infrastructure.persistence.repositories.mappers import SimpleMapperFactory
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.resolution import (
    question_digest_column,
)

logger = get_logger(__name__)

# Use SimpleMapperFactory to eliminate boilerplate - this replaces ~42 lines of repetitive code
TrackLikeMapper = SimpleMapperFactory.create(
    DBTrackLike,
    TrackLike,
)


def _not_liked_on(service: str) -> ColumnElement[bool]:
    """No like of the same user and track exists on ``service``."""
    there = DBTrackLike.__table__.alias("there")
    return ~exists().where(
        there.c.user_id == DBTrackLike.user_id,
        there.c.track_id == DBTrackLike.track_id,
        there.c.service == service,
    )


def _may_be_there(service: str, *, needs_isrc: bool) -> ColumnElement[bool]:
    """``service`` has an id for the song, or can be asked for it and was not yet."""
    return exists().where(
        DBTrackMapping.track_id == DBTrackLike.track_id,
        DBTrackMapping.connector_name == service,
        live_only(DBTrackMapping),
    ) | exists().where(
        DBTrack.id == DBTrackLike.track_id,
        DBTrack.isrc.is_not(None) if needs_isrc else true(),
        ~exists().where(
            DBResolutionNegative.kind == "not_on_service",
            DBResolutionNegative.user_id == DBTrackLike.user_id,
            DBResolutionNegative.candidate_track_id == DBTrack.id,
            DBResolutionNegative.connector_name == service,
            DBResolutionNegative.content_digest == question_digest_column(),
        ),
    )


def _has_an_artist() -> ColumnElement[bool]:
    """A service finds the song by its names."""
    first = func.jsonb_extract_path_text(DBTrack.artists, "names", "0", type_=String())
    return exists().where(DBTrack.id == DBTrackLike.track_id, first != UNKNOWN_ARTIST)


class TrackLikeRepository(BaseRepository[DBTrackLike, TrackLike]):
    """Repository for track like operations."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize repository with session and mapper."""
        super().__init__(
            session=session,
            model_class=DBTrackLike,
            mapper=TrackLikeMapper(),
        )

    @db_operation("get_track_likes")
    async def get_track_likes(
        self,
        track_id: UUID,
        *,
        user_id: str,
        services: list[str] | None = None,
    ) -> list[TrackLike]:
        """Get likes for a track across services, scoped to user."""
        conditions = [
            self.model_class.track_id == track_id,
            self.model_class.user_id == user_id,
        ]

        if services:
            conditions.append(self.model_class.service.in_(services))

        return await self.find_by(conditions)

    @db_operation("get_likes")
    async def get_likes(
        self, track_ids: Sequence[UUID], services: Sequence[str], *, user_id: str
    ) -> list[TrackLike]:
        """The likes of these songs on the given services, with their dates."""
        return await self.find_by([
            self.model_class.track_id.in_(track_ids),
            self.model_class.user_id == user_id,
            self.model_class.service.in_(services),
        ])

    @db_operation("get_liked_status_batch")
    async def get_liked_status_batch(
        self,
        track_ids: list[UUID],
        services: list[str] | None = None,
        *,
        user_id: str,
    ) -> dict[UUID, set[str]]:
        """Find which services each track is liked on, in 1 query."""
        if not track_ids:
            return {}
        stmt = select(DBTrackLike.track_id, DBTrackLike.service).where(
            DBTrackLike.track_id.in_(track_ids),
            DBTrackLike.user_id == user_id,
        )
        if services is not None:
            stmt = stmt.where(DBTrackLike.service.in_(services))
        rows = (await self.session.execute(stmt)).all()
        result: dict[UUID, set[str]] = {}
        for track_id, service in rows:
            result.setdefault(track_id, set()).add(service)
        return result

    @db_operation("count_liked_tracks")
    async def count_liked_tracks(
        self,
        service: str,
        *,
        user_id: str,
    ) -> int:
        """Count liked tracks for a service, scoped to user."""
        stmt = self.count([
            self.model_class.service == service,
            self.model_class.user_id == user_id,
        ])
        result = await self.session.execute(stmt)
        return result.scalar_one()

    @db_operation("count_liked_tracks_by_service")
    async def count_liked_tracks_by_service(
        self,
        services: Sequence[str],
        *,
        user_id: str,
    ) -> dict[str, int]:
        """Count likes per service in one grouped query, scoped to user.

        Batch counterpart to ``count_liked_tracks``: N services cost one
        round-trip instead of N. A service with no matching rows is absent
        from the GROUP BY result, so it is filled in as 0.
        """
        if not services:
            return {}

        stmt = (
            select(DBTrackLike.service, func.count())
            .where(
                DBTrackLike.service.in_(services),
                DBTrackLike.user_id == user_id,
            )
            .group_by(DBTrackLike.service)
        )
        result = await self.session.execute(stmt)
        counts = dict(result.all())
        return {service: counts.get(service, 0) for service in services}

    @db_operation("get_all_liked_tracks")
    async def get_all_liked_tracks(
        self,
        service: str,
        *,
        user_id: str,
        sort_by: str | None = None,
    ) -> list[TrackLike]:
        """Get all tracks liked on a specific service, scoped to user."""
        conditions = [
            self.model_class.service == service,
            self.model_class.user_id == user_id,
        ]

        # Handle special sorting cases that require custom queries
        if sort_by in ["title_asc", "random"]:
            stmt = select(self.model_class)
            for condition in conditions:
                stmt = stmt.where(condition)

            if sort_by == "title_asc":
                # Join with tracks table for title sorting
                stmt = stmt.join(DBTrack, self.model_class.track_id == DBTrack.id)
                stmt = stmt.order_by(DBTrack.title)
            elif sort_by == "random":
                stmt = stmt.order_by(func.random())

            result = await self.session.execute(stmt)
            db_models = result.scalars().all()
            return [await self.mapper.to_domain(model) for model in db_models]

        # Use base repository for simple field sorting
        order_by = None
        if sort_by == "liked_at_desc":
            order_by = ("liked_at", False)  # DESC
        elif sort_by == "liked_at_asc":
            order_by = ("liked_at", True)  # ASC

        return await self.find_by(conditions, order_by=order_by)

    @db_operation("get_unsynced_likes")
    async def get_unsynced_likes(
        self,
        source_service: str,
        target_service: str,
        *,
        user_id: str,
    ) -> list[TrackLike]:
        """Get tracks liked in source_service with no like in target_service."""
        return await self.find_by([
            DBTrackLike.service == source_service,
            DBTrackLike.user_id == user_id,
            _not_liked_on(target_service),
        ])

    @db_operation("count_likes_to_send")
    async def count_likes_to_send(
        self,
        source_service: str,
        target_services: Sequence[str],
        *,
        by_id: Collection[str],
        needs_isrc: Collection[str],
        user_id: str,
    ) -> dict[str, int]:
        """Count the likes that each target still lacks and can take, in one query."""
        if not target_services:
            return {}
        row = await self.session.execute(
            select(*[
                func.count().filter(
                    _not_liked_on(target),
                    _may_be_there(target, needs_isrc=target in needs_isrc)
                    if target in by_id
                    else _has_an_artist(),
                )
                for target in target_services
            ]).where(
                DBTrackLike.service == source_service, DBTrackLike.user_id == user_id
            )
        )
        return dict(zip(target_services, row.one(), strict=True))

    @db_operation("save_track_likes_batch")
    async def save_track_likes_batch(
        self,
        likes: list[tuple[UUID, str, datetime | None]],
        *,
        user_id: str,
    ) -> list[TrackLike]:
        """Insert or refresh like rows in bulk.

        Args:
            likes: List of (track_id, service, liked_at) tuples. A ``None``
                ``liked_at`` is stamped with the current time.
            user_id: Owner's user ID.

        Returns:
            List of saved TrackLike domain objects.
        """
        now = datetime.now(UTC)
        entities: list[dict[str, object]] = [
            {
                "user_id": user_id,
                "track_id": track_id,
                "service": service,
                "liked_at": liked_at or now,
            }
            for track_id, service, liked_at in likes
        ]

        if not entities:
            return []

        return await self.bulk_upsert(
            entities=entities,
            lookup_keys=["user_id", "track_id", "service"],
        )

    @db_operation("delete_track_likes_batch")
    async def delete_track_likes_batch(
        self,
        likes: list[tuple[UUID, str]],
        *,
        user_id: str,
    ) -> int:
        """Delete like rows in bulk; pairs with no row are ignored."""
        if not likes:
            return 0
        stmt = delete(DBTrackLike).where(
            DBTrackLike.user_id == user_id,
            in_batch([DBTrackLike.track_id, DBTrackLike.service], likes),
        )
        return rows_affected(await self.session.execute(stmt))
