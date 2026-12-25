"""Artist favorites: presence rows, never a state flag.

A group of artists is a favorite when any of them has a row, so each method
reads or writes the whole group of the artist that it gets.

The row exists while the artist is favorited and is deleted when it is not, so
``favorite`` is an idempotent upsert and ``unfavorite`` a delete. Both report
whether they changed anything, which is what the UI's optimistic toggle needs
to reconcile against.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.infrastructure.persistence.database.models import DBArtist, DBArtistFavorite
from src.infrastructure.persistence.repositories._shared.artist_groups import (
    shown_as,
    shown_with,
)
from src.infrastructure.persistence.repositories.base_repo import rows_affected
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

logger = get_logger(__name__)


def favorite_leads(user_id: str) -> Select[UUID]:
    """The lead of each artist that the user favorited."""
    return (
        select(shown_as())
        .join(DBArtistFavorite, DBArtistFavorite.artist_id == DBArtist.id)
        .where(DBArtistFavorite.user_id == user_id, DBArtist.user_id == user_id)
    )


class ArtistFavoriteRepository:
    """Repository for the artists a user favorited.

    Presence rows are never read back as entities, so there is no mapper and
    no ``BaseRepository`` — every method is one statement on the session.
    """

    session: AsyncSession

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with database session."""
        self.session = session

    @db_operation("favorite_artist")
    async def favorite(self, artist_id: UUID, *, user_id: str) -> bool:
        """Favorite an artist. False when its group was a favorite already.

        ``DO NOTHING`` rather than ``DO UPDATE``: re-favoriting is not a new
        decision, and rewriting ``favorited_at`` would lose when the user
        actually made it.
        """
        if await self.get_favorite_status_batch([artist_id], user_id=user_id):
            return False
        now = datetime.now(UTC)
        stmt = (
            pg_insert(DBArtistFavorite)
            .values(
                user_id=user_id,
                artist_id=artist_id,
                favorited_at=now,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "artist_id"])
            .returning(DBArtistFavorite.artist_id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    @db_operation("unfavorite_artist")
    async def unfavorite(self, artist_id: UUID, *, user_id: str) -> bool:
        """Take the favorite off every artist of the group. True when there was one."""
        result = await self.session.execute(
            delete(DBArtistFavorite).where(
                DBArtistFavorite.artist_id.in_(
                    shown_with([artist_id], user_id=user_id)
                ),
                DBArtistFavorite.user_id == user_id,
            )
        )
        return rows_affected(result) > 0

    @db_operation("get_favorite_status_batch")
    async def get_favorite_status_batch(
        self, artist_ids: Sequence[UUID], *, user_id: str
    ) -> set[UUID]:
        """Which of the given artists are in a favorite group — one query for a page."""
        if not artist_ids:
            return set()
        result = await self.session.execute(
            select(DBArtist.id).where(
                DBArtist.id.in_(artist_ids),
                DBArtist.user_id == user_id,
                shown_as().in_(favorite_leads(user_id).correlate(None)),
            )
        )
        return set(result.scalars().all())

    @db_operation("get_favorite_artist_ids")
    async def get_favorite_artist_ids(self, *, user_id: str) -> frozenset[UUID]:
        """Every artist of the favorite groups, for filters that need the whole set."""
        favorited = select(DBArtistFavorite.artist_id).where(
            DBArtistFavorite.user_id == user_id
        )
        result = await self.session.execute(shown_with(favorited, user_id=user_id))
        return frozenset(result.scalars().all())


__all__ = ["ArtistFavoriteRepository", "favorite_leads"]
