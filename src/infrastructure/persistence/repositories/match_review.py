"""Repository for match review queue operations.

Handles persistence of proposed track-to-connector matches awaiting human
review, including listing pending reviews and resolving (accept/reject).
"""

# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownMemberType=false
# Legitimate: SQLAlchemy JSON columns produce unknown types for artists field

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

import attrs
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.config import get_logger
from src.config.constants import ReviewStatus
from src.domain.entities.match_review import MatchReview
from src.infrastructure.persistence.database.models import (
    DBMatchReview,
)
from src.infrastructure.persistence.repositories._shared.values import in_batch
from src.infrastructure.persistence.repositories.base_repo import BaseRepository
from src.infrastructure.persistence.repositories.mappers import SimpleMapperFactory
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

logger = get_logger(__name__)

MatchReviewMapper = SimpleMapperFactory.create(DBMatchReview, MatchReview)


class MatchReviewRepository(BaseRepository[DBMatchReview, MatchReview]):
    """Repository for match review queue operations."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(
            session=session,
            model_class=DBMatchReview,
            mapper=MatchReviewMapper(),
        )

    @db_operation("list_pending_reviews")
    async def list_pending_reviews(
        self,
        *,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        sort_by: str = "confidence_desc",
    ) -> tuple[list[MatchReview], int]:
        """List pending reviews with pagination and sorting, scoped to user.

        Returns:
            Tuple of (reviews, total_count).
        """
        base_filter = [
            DBMatchReview.status == ReviewStatus.PENDING,
            DBMatchReview.user_id == user_id,
        ]

        # Count total
        count_stmt = select(func.count(DBMatchReview.id)).where(*base_filter)
        count_result = await self.session.execute(count_stmt)
        total = count_result.scalar_one()

        # Build query with connector track joined for display fields
        stmt = (
            select(DBMatchReview)
            .where(*base_filter)
            .options(selectinload(DBMatchReview.connector_track))
        )

        # Apply sorting
        match sort_by:
            case "confidence_desc":
                stmt = stmt.order_by(
                    DBMatchReview.confidence.desc(), DBMatchReview.id.desc()
                )
            case "confidence_asc":
                stmt = stmt.order_by(
                    DBMatchReview.confidence.asc(), DBMatchReview.id.asc()
                )
            case "created_at_desc":
                stmt = stmt.order_by(
                    DBMatchReview.created_at.desc(), DBMatchReview.id.desc()
                )
            case "created_at_asc":
                stmt = stmt.order_by(
                    DBMatchReview.created_at.asc(), DBMatchReview.id.asc()
                )
            case _:
                stmt = stmt.order_by(
                    DBMatchReview.confidence.desc(), DBMatchReview.id.desc()
                )

        stmt = stmt.limit(limit).offset(offset)
        result = await self.session.execute(stmt)
        db_reviews = list(result.scalars().all())

        # Map to domain with denormalized display fields from connector_track
        reviews: list[MatchReview] = []
        for db_review in db_reviews:
            review = await self.mapper.to_domain(db_review)
            # Enrich with connector track display data
            ct = db_review.connector_track
            artists_raw = ct.artists or {}
            artist_names = _extract_artist_names(artists_raw)
            review = attrs.evolve(
                review,
                connector_track_title=ct.title,
                connector_track_artists=artist_names,
            )
            reviews.append(review)

        return reviews, total

    @db_operation("get_review_by_id")
    async def get_review_by_id(
        self, review_id: UUID, *, user_id: str
    ) -> MatchReview | None:
        """Get a single review by ID, verifying ownership."""
        return await self.find_one_by([
            self.model_class.id == review_id,
            self.model_class.user_id == user_id,
        ])

    @db_operation("create_reviews_batch")
    async def create_reviews_batch(
        self, reviews: list[MatchReview]
    ) -> list[MatchReview]:
        """Create or refresh review entries, never resurrecting a resolved one.

        A blanket ``SET status = EXCLUDED.status`` flips an already-REJECTED row
        back to PENDING on the next import, so the person who dismissed a bad
        match is asked the same question forever — and the reviewed_at stamp
        that proved they answered is overwritten too. ``update_where`` guards
        it: a pending row gets fresher evidence, and an accepted or rejected
        one is left exactly as the human left it.

        This was briefly hand-rolled because ``bulk_upsert`` could not express
        that predicate; it can now, and going back through it restores the
        savepoint the hand-rolled version lost. Without one, a single 23503
        from a connector track cascaded away between phases aborts the caller's
        whole import transaction instead of costing one review row.

        Returns:
            The reviews actually inserted or refreshed. Rows the guard skipped
            are absent, so a caller cannot report a question it never asked.
        """
        if not reviews:
            return []

        return await self.bulk_upsert(
            [
                {
                    "user_id": r.user_id,
                    "track_id": r.track_id,
                    "connector_name": r.connector_name,
                    "connector_track_id": r.connector_track_id,
                    "match_method": r.match_method,
                    "confidence": r.confidence,
                    "match_weight": r.match_weight,
                    "confidence_evidence": r.confidence_evidence,
                    "status": r.status,
                }
                for r in reviews
            ],
            lookup_keys=[
                "user_id",
                "track_id",
                "connector_name",
                "connector_track_id",
            ],
            update_where=DBMatchReview.status == ReviewStatus.PENDING,
        )

    @db_operation("existing_review_keys")
    async def existing_review_keys(
        self, keys: Sequence[tuple[UUID, UUID]]
    ) -> frozenset[tuple[UUID, UUID]]:
        """Which (track_id, connector_track_id) pairs already have a row, any status.

        "Which questions were already asked" is not answerable from what a batch
        write returns: a still-pending row is deliberately rewritten and reported
        so its evidence stays fresh. Only the rows that existed *before* the
        write separate a first offer from a repeat, and status is irrelevant to
        that — an answered review is as much a question already asked as an
        unanswered one.
        """
        if not keys:
            return frozenset()

        stmt = select(DBMatchReview.track_id, DBMatchReview.connector_track_id).where(
            in_batch([DBMatchReview.track_id, DBMatchReview.connector_track_id], keys)
        )
        result = await self.session.execute(stmt)
        return frozenset(result.all())

    @db_operation("update_review_status")
    async def update_review_status(self, review_id: UUID, status: str) -> MatchReview:
        """Update a review's status (accept/reject)."""
        updates: dict[str, object] = {"status": status}
        if status in (ReviewStatus.ACCEPTED, ReviewStatus.REJECTED):
            updates["reviewed_at"] = datetime.now(UTC)
        return await self.update(review_id, updates)

    @db_operation("accept_pending")
    async def accept_pending(
        self, track_id: UUID, connector_track_id: UUID, *, user_id: str
    ) -> None:
        """Accept the open review of a pair, if there is one."""
        _ = await self.session.execute(
            update(DBMatchReview)
            .where(
                DBMatchReview.user_id == user_id,
                DBMatchReview.track_id == track_id,
                DBMatchReview.connector_track_id == connector_track_id,
                DBMatchReview.status == ReviewStatus.PENDING,
            )
            .values(status=ReviewStatus.ACCEPTED, reviewed_at=datetime.now(UTC))
        )

    @db_operation("count_pending")
    async def count_pending(self, *, user_id: str) -> int:
        """Count pending reviews, scoped to user."""
        stmt = select(func.count(DBMatchReview.id)).where(
            DBMatchReview.status == ReviewStatus.PENDING,
            DBMatchReview.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    @db_operation("count_stale_pending")
    async def count_stale_pending(self, older_than_days: int, *, user_id: str) -> int:
        """Count pending reviews older than the given threshold, scoped to user."""

        cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
        stmt = select(func.count(DBMatchReview.id)).where(
            DBMatchReview.status == ReviewStatus.PENDING,
            DBMatchReview.user_id == user_id,
            DBMatchReview.created_at < cutoff,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    @db_operation("count_created_since")
    async def count_created_since(self, days: int, *, user_id: str) -> int:
        """Count reviews (any status) created within the last N days, scoped to user.

        Review-inflow signal — how fast new reviews are entering the queue,
        independent of whether they've since been resolved.
        """
        cutoff = datetime.now(UTC) - timedelta(days=days)
        stmt = select(func.count(DBMatchReview.id)).where(
            DBMatchReview.user_id == user_id,
            DBMatchReview.created_at >= cutoff,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    @db_operation("count_pending_by_method")
    async def count_pending_by_method(self, *, user_id: str) -> dict[str, int]:
        """Count pending reviews grouped by match_method, scoped to user."""
        stmt = (
            select(DBMatchReview.match_method, func.count(DBMatchReview.id))
            .where(
                DBMatchReview.status == ReviewStatus.PENDING,
                DBMatchReview.user_id == user_id,
            )
            .group_by(DBMatchReview.match_method)
        )
        result = await self.session.execute(stmt)
        # .all() materializes typed 2-tuples; dict() over that plain list avoids
        # the dict(Result) mapping-protocol misfire (Result exposes .keys(), so
        # dict() would treat it as a mapping and try to subscript it).
        return dict(result.all())


def _extract_artist_names(artists_data: object) -> list[str]:
    """Extract artist name strings from JSON-stored artists field.

    Handles both formats: {"names": ["A", "B"]} and [{"name": "A"}, ...].
    """
    if isinstance(artists_data, dict):
        names = artists_data.get("names", [])
        if isinstance(names, list):
            return [str(n) for n in names]
    if isinstance(artists_data, list):
        return [
            str(a["name"]) if isinstance(a, dict) and "name" in a else str(a)
            for a in artists_data
        ]
    return []
