"""Track repository for like operations.

A like is a row for ``(user_id, track_id, service)``. One that mixd took back at the
service keeps its row, and only ``get_records`` gives it: everywhere else the song has
no like. What mixd sends to a service, and what it takes back there, follows from the
ratings.
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    String,
    and_,
    delete,
    exists,
    func,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.domain.entities import TrackLike
from src.domain.entities.preference import PreferenceState
from src.domain.entities.track import UNKNOWN_ARTIST
from src.infrastructure.persistence.database.live_rows import live_only
from src.infrastructure.persistence.database.models import (
    DBResolutionNegative,
    DBTrack,
    DBTrackLike,
    DBTrackMapping,
    DBTrackPreference,
    DBTrackPreferenceEvent,
)
from src.infrastructure.persistence.repositories._shared.values import (
    batch_table,
    in_batch,
)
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


type _Rows = type[DBTrackLike | DBTrackPreference]

# The row is a like, and not the trace of one that mixd took back.
_IS_A_LIKE = DBTrackLike.taken_back_at.is_(None)


def _is_rated(states: Collection[PreferenceState]) -> ColumnElement[bool]:
    return DBTrackPreference.state.in_(states)


def _not_liked_on(service: str) -> ColumnElement[bool]:
    """No like of the rated song exists on ``service``."""
    return ~exists().where(
        DBTrackLike.user_id == DBTrackPreference.user_id,
        DBTrackLike.track_id == DBTrackPreference.track_id,
        DBTrackLike.service == service,
        _IS_A_LIKE,
    )


def _has_an_id(song: _Rows, service: str) -> ColumnElement[bool]:
    return exists().where(
        DBTrackMapping.track_id == song.track_id,
        DBTrackMapping.connector_name == service,
        live_only(DBTrackMapping),
    )


def _may_be_there(service: str, *, needs_isrc: bool) -> ColumnElement[bool]:
    """``service`` has an id for the song, or can be asked for it and was not yet."""
    return _has_an_id(DBTrackPreference, service) | exists().where(
        DBTrack.id == DBTrackPreference.track_id,
        DBTrack.isrc.is_not(None) if needs_isrc else true(),
        ~exists().where(
            DBResolutionNegative.kind == "not_on_service",
            DBResolutionNegative.user_id == DBTrackPreference.user_id,
            DBResolutionNegative.candidate_track_id == DBTrack.id,
            DBResolutionNegative.connector_name == service,
            DBResolutionNegative.content_digest == question_digest_column(),
        ),
    )


def _has_an_artist(song: _Rows) -> ColumnElement[bool]:
    """A service finds the song by its names."""
    first = func.jsonb_extract_path_text(DBTrack.artists, "names", "0", type_=String())
    return exists().where(DBTrack.id == song.track_id, first != UNKNOWN_ARTIST)


def _is_to_take_back(
    service: str, states: Collection[PreferenceState], *, by_id: bool
) -> ColumnElement[bool]:
    """The user turned the song down by hand, and that is still the last word.

    A like is deleted at the service for this, so every doubt says no. A rating that
    came from a service or a playlist after the request ends it, also when that rating
    is gone again.
    """
    rating = and_(
        DBTrackPreference.user_id == DBTrackLike.user_id,
        DBTrackPreference.track_id == DBTrackLike.track_id,
    )
    return and_(
        DBTrackLike.service == service,
        _IS_A_LIKE,
        DBTrackLike.removal_asked_at.is_not(None),
        ~exists().where(
            rating, or_(_is_rated(states), DBTrackPreference.source != "manual")
        ),
        ~exists().where(
            DBTrackPreferenceEvent.user_id == DBTrackLike.user_id,
            DBTrackPreferenceEvent.track_id == DBTrackLike.track_id,
            DBTrackPreferenceEvent.source != "manual",
            DBTrackPreferenceEvent.created_at > DBTrackLike.removal_asked_at,
        ),
        _has_an_id(DBTrackLike, service) if by_id else _has_an_artist(DBTrackLike),
    )


class TrackLikeRepository(BaseRepository[DBTrackLike, TrackLike]):
    """Repository for track like operations."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize repository with session and mapper."""
        super().__init__(
            session=session,
            model_class=DBTrackLike,
            mapper=TrackLikeMapper(),
        )

    @db_operation("get_likes")
    async def get_likes(
        self, track_ids: Sequence[UUID], services: Sequence[str], *, user_id: str
    ) -> list[TrackLike]:
        """The likes of these songs on the given services, with their dates."""
        return await self.find_by([
            self.model_class.track_id.in_(track_ids),
            self.model_class.user_id == user_id,
            self.model_class.service.in_(services),
            _IS_A_LIKE,
        ])

    @db_operation("count_liked_tracks_by_service")
    async def count_liked_tracks_by_service(
        self,
        services: Sequence[str],
        *,
        user_id: str,
    ) -> dict[str, int]:
        """Count likes per service in one grouped query, scoped to user.

        A service with no matching rows is absent from the GROUP BY result, so it is
        filled in as 0.
        """
        if not services:
            return {}

        stmt = (
            select(DBTrackLike.service, func.count())
            .where(
                DBTrackLike.service.in_(services),
                DBTrackLike.user_id == user_id,
                _IS_A_LIKE,
            )
            .group_by(DBTrackLike.service)
        )
        result = await self.session.execute(stmt)
        counts = dict(result.all())
        return {service: counts.get(service, 0) for service in services}

    @db_operation("get_unsynced_likes")
    async def get_unsynced_likes(
        self, service: str, states: Collection[PreferenceState], *, user_id: str
    ) -> dict[UUID, datetime]:
        """The songs with one of these ratings and no like on the service."""
        rows = await self.session.execute(
            select(DBTrackPreference.track_id, DBTrackPreference.preferred_at).where(
                DBTrackPreference.user_id == user_id,
                _is_rated(states),
                _not_liked_on(service),
            )
        )
        return dict(rows.tuples().all())

    @db_operation("count_likes_to_send")
    async def count_likes_to_send(
        self,
        ratings: Mapping[str, Collection[PreferenceState]],
        *,
        by_id: Collection[str],
        needs_isrc: Collection[str],
        user_id: str,
    ) -> dict[str, int]:
        """Count the likes that each service still lacks and can take, in one query."""
        if not ratings:
            return {}
        row = await self.session.execute(
            select(*[
                func.count().filter(
                    _is_rated(states),
                    _not_liked_on(service),
                    _may_be_there(service, needs_isrc=service in needs_isrc)
                    if service in by_id
                    else _has_an_artist(DBTrackPreference),
                )
                for service, states in ratings.items()
            ])
            .select_from(DBTrackPreference)
            .where(DBTrackPreference.user_id == user_id)
        )
        return dict(zip(ratings, row.one(), strict=True))

    @db_operation("get_likes_to_take_back")
    async def get_likes_to_take_back(
        self,
        service: str,
        states: Collection[PreferenceState],
        *,
        by_id: bool,
        user_id: str,
        track_ids: Sequence[UUID] | None = None,
    ) -> list[UUID]:
        """The songs whose like the next export takes back at the service."""
        stmt = select(DBTrackLike.track_id).where(
            DBTrackLike.user_id == user_id,
            _is_to_take_back(service, states, by_id=by_id),
        )
        if track_ids is not None:
            stmt = stmt.where(DBTrackLike.track_id.in_(track_ids))
        return list(await self.session.scalars(stmt))

    @db_operation("count_likes_to_take_back")
    async def count_likes_to_take_back(
        self,
        ratings: Mapping[str, Collection[PreferenceState]],
        *,
        by_id: Collection[str],
        user_id: str,
    ) -> dict[str, int]:
        """Count what ``get_likes_to_take_back`` gives for each service, in one query."""
        if not ratings:
            return {}
        row = await self.session.execute(
            select(*[
                func.count().filter(
                    _is_to_take_back(service, states, by_id=service in by_id)
                )
                for service, states in ratings.items()
            ])
            .select_from(DBTrackLike)
            .where(
                DBTrackLike.user_id == user_id,
                DBTrackLike.removal_asked_at.is_not(None),
            )
        )
        return dict(zip(ratings, row.one(), strict=True))

    @db_operation("get_records")
    async def get_records(
        self, track_ids: Sequence[UUID], service: str, *, user_id: str
    ) -> dict[UUID, TrackLike]:
        """What is on record for each song, also the likes that mixd took back."""
        if not track_ids:
            return {}
        records = await self.find_by([
            DBTrackLike.track_id.in_(track_ids),
            DBTrackLike.user_id == user_id,
            DBTrackLike.service == service,
        ])
        return {record.track_id: record for record in records}

    @db_operation("mark_taken_back")
    async def mark_taken_back(
        self, likes: Sequence[tuple[UUID, str]], *, user_id: str
    ) -> None:
        """Note that mixd took these likes back by now. The rows stay."""
        if not likes:
            return
        await self.session.execute(
            update(DBTrackLike)
            .where(
                DBTrackLike.user_id == user_id,
                in_batch([DBTrackLike.track_id, DBTrackLike.service], likes),
            )
            .values(taken_back_at=datetime.now(UTC))
        )

    @db_operation("ask_removals")
    async def ask_removals(
        self, likes: Sequence[tuple[UUID, str, datetime]], *, user_id: str
    ) -> None:
        """Mark likes, for the next export to take back. Pairs with no row are ignored."""
        if not likes:
            return
        asked = batch_table(
            "asked",
            [
                DBTrackLike.track_id,
                DBTrackLike.service,
                DBTrackLike.removal_asked_at,
            ],
            likes,
        )
        await self.session.execute(
            update(DBTrackLike)
            .where(
                DBTrackLike.user_id == user_id,
                DBTrackLike.track_id == asked.c.track_id,
                DBTrackLike.service == asked.c.service,
                _IS_A_LIKE,
            )
            .values(removal_asked_at=asked.c.removal_asked_at)
        )

    @db_operation("cancel_removals")
    async def cancel_removals(
        self, likes: Sequence[tuple[UUID, str]], *, user_id: str
    ) -> None:
        """Clear the marks of these likes."""
        if not likes:
            return
        await self.session.execute(
            update(DBTrackLike)
            .where(
                DBTrackLike.user_id == user_id,
                DBTrackLike.removal_asked_at.is_not(None),
                _IS_A_LIKE,
                in_batch([DBTrackLike.track_id, DBTrackLike.service], likes),
            )
            .values(removal_asked_at=None)
        )

    @db_operation("cancel_removals_of_rated")
    async def cancel_removals_of_rated(
        self, service: str, states: Collection[PreferenceState], *, user_id: str
    ) -> None:
        """Clear the marks of the songs that have one of these ratings."""
        await self.session.execute(
            update(DBTrackLike)
            .where(
                DBTrackLike.user_id == user_id,
                DBTrackLike.service == service,
                DBTrackLike.removal_asked_at.is_not(None),
                _IS_A_LIKE,
                exists().where(
                    DBTrackPreference.user_id == DBTrackLike.user_id,
                    DBTrackPreference.track_id == DBTrackLike.track_id,
                    _is_rated(states),
                ),
            )
            .values(removal_asked_at=None)
        )

    @db_operation("save_track_likes_batch")
    async def save_track_likes_batch(
        self,
        likes: list[tuple[UUID, str, datetime | None]],
        *,
        user_id: str,
    ) -> list[TrackLike]:
        """Insert or refresh like rows in bulk.

        A refreshed one is a like again: not to be taken back, nor taken back already.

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
                "removal_asked_at": None,
                "taken_back_at": None,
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
