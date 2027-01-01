"""Repository for playlist assignment persistence."""

from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.config import get_logger
from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
    PlaylistRuleSummary,
    RestoredRule,
)
from src.domain.entities.preference import PreferenceState
from src.infrastructure.persistence.database.models import (
    DBConnectorPlaylist,
    DBPlaylistAssignment,
    DBPlaylistAssignmentMember,
    DBTrackPreference,
)
from src.infrastructure.persistence.repositories._shared.values import insert_rows
from src.infrastructure.persistence.repositories.base_repo import BaseRepository
from src.infrastructure.persistence.repositories.mappers import SimpleMapperFactory
from src.infrastructure.persistence.repositories.playlist.connector import seen_by
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

logger = get_logger(__name__)

PlaylistAssignmentMapper = SimpleMapperFactory.create(
    DBPlaylistAssignment, PlaylistAssignment
)


class PlaylistAssignmentRepository(
    BaseRepository[DBPlaylistAssignment, PlaylistAssignment]
):
    """Repository for playlist assignments and the songs that each has handled.

    A removed assignment stays in the table, and every list leaves it out.
    """

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(
            session=session,
            model_class=DBPlaylistAssignment,
            mapper=PlaylistAssignmentMapper(),
        )

    @db_operation("list_for_user")
    async def list_for_user(
        self, *, user_id: str, for_update: bool = False
    ) -> list[PlaylistAssignment]:
        return await self._standing(user_id=user_id, for_update=for_update)

    async def _standing(
        self, *conditions: ColumnElement[bool], user_id: str, for_update: bool
    ) -> list[PlaylistAssignment]:
        """The rules that aren't removed, locked in one order."""
        stmt = (
            self
            .select()
            .where(
                self.model_class.user_id == user_id,
                self.model_class.removed_at.is_(None),
                *conditions,
            )
            .order_by(self.model_class.id)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return await self.mapper.map_collection(await self._execute_query(stmt))

    @db_operation("list_summaries")
    async def list_summaries(
        self, *, user_id: str, connector_playlist_ids: Collection[UUID] | None = None
    ) -> list[PlaylistRuleSummary]:
        """Rules with their playlist.

        One that the user can't see has the name that the rule kept, or else its id:
        the stored playlist can have another user's version by now.
        """
        seen = seen_by(user_id)
        songs = (
            select(func.count())
            .where(DBPlaylistAssignmentMember.assignment_id == self.model_class.id)
            .scalar_subquery()
        )
        name = case(
            (seen, DBConnectorPlaylist.name),
            else_=func.coalesce(
                self.model_class.playlist_name,
                DBConnectorPlaylist.connector_playlist_identifier,
            ),
        )
        stmt: Select[DBPlaylistAssignment, str, str, str | None, int, bool] = (
            select(
                self.model_class,
                DBConnectorPlaylist.connector_name,
                name,
                case((seen, DBConnectorPlaylist.cover_url)),
                songs,
                seen,
            )
            .join(
                DBConnectorPlaylist,
                DBConnectorPlaylist.id == self.model_class.connector_playlist_id,
            )
            .where(
                self.model_class.user_id == user_id,
                self.model_class.removed_at.is_(None),
            )
            .order_by(
                DBConnectorPlaylist.connector_name,
                func.lower(name),
                self.model_class.connector_playlist_id,
                self.model_class.action_type.desc(),
                self.model_class.action_value,
            )
        )
        if connector_playlist_ids is not None:
            stmt = stmt.where(
                self.model_class.connector_playlist_id.in_(connector_playlist_ids)
            )
        summaries: list[PlaylistRuleSummary] = []
        for (
            row,
            connector,
            title,
            image,
            count,
            accessible,
        ) in await self.session.execute(stmt):
            rule = await self.mapper.to_domain(row)
            summaries.append(
                PlaylistRuleSummary(
                    id=rule.id,
                    connector_name=connector,
                    connector_playlist_id=rule.connector_playlist_id,
                    playlist_name=title,
                    image_url=image,
                    action_type=rule.action_type,
                    action_value=rule.action_value,
                    song_count=count,
                    last_run_at=rule.last_run_at,
                    unreadable_since=row.unreadable_since,
                    accessible=accessible,
                )
            )
        return summaries

    @db_operation("list_for_ids")
    async def list_for_ids(
        self,
        assignment_ids: Sequence[UUID],
        *,
        user_id: str,
        with_removed: bool = False,
    ) -> list[PlaylistAssignment]:
        if not assignment_ids:
            return []
        conditions = [
            self.model_class.user_id == user_id,
            self.model_class.id.in_(assignment_ids),
        ]
        if not with_removed:
            conditions.append(self.model_class.removed_at.is_(None))
        return await self.find_by(conditions)

    @db_operation("list_for_connector_playlist")
    async def list_for_connector_playlist(
        self, connector_playlist_id: UUID, *, user_id: str, for_update: bool = False
    ) -> list[PlaylistAssignment]:
        return await self._standing(
            self.model_class.connector_playlist_id == connector_playlist_id,
            user_id=user_id,
            for_update=for_update,
        )

    @db_operation("create_assignments")
    async def create_assignments(
        self, assignments: Sequence[PlaylistAssignment], *, user_id: str
    ) -> list[PlaylistAssignment]:
        """Insert the rules that are not there yet, and give those.

        A playlist that has another rating rule keeps it.
        """
        if not assignments:
            return []
        entities: list[dict[str, object]] = [
            {
                "id": a.id,
                "user_id": user_id,
                "connector_playlist_id": a.connector_playlist_id,
                "action_type": a.action_type,
                "action_value": a.action_value,
                "playlist_name": a.playlist_name,
            }
            for a in assignments
        ]
        entities = self._deduplicate_batch(
            entities,
            ["connector_playlist_id", "action_type", "action_value"],
            label="create_assignments",
        )
        self._add_timestamps(entities)

        async with self.session.begin_nested():
            stmt = (
                pg_insert(self.model_class)
                .values(entities)
                .on_conflict_do_nothing()
                .returning(self.model_class.id)
            )
            result = await self.session.execute(stmt)
            inserted_ids = {row[0] for row in result.all()}

        return [a for a in assignments if a.id in inserted_ids]

    @db_operation("change_rating")
    async def change_rating(
        self, assignment_ids: Sequence[UUID], rating: PreferenceState, *, user_id: str
    ) -> None:
        _ = await self.session.execute(
            update(self.model_class)
            .where(
                self.model_class.user_id == user_id,
                self.model_class.id.in_(assignment_ids),
                self.model_class.action_type == "set_preference",
            )
            .values(action_value=rating)
        )

    @db_operation("list_songs_rated_by")
    async def list_songs_rated_by(
        self, assignment_ids: Sequence[UUID], *, user_id: str
    ) -> list[UUID]:
        if not assignment_ids:
            return []
        rule, member = self.model_class, DBPlaylistAssignmentMember
        other_rule = aliased(DBPlaylistAssignment)
        other_member = aliased(DBPlaylistAssignmentMember)
        given_by_another = (
            select(other_member.id)
            .join(other_rule, other_rule.id == other_member.assignment_id)
            .where(
                other_member.track_id == member.track_id,
                other_rule.user_id == user_id,
                other_rule.removed_at.is_(None),
                other_rule.action_type == "set_preference",
                other_rule.action_value == rule.action_value,
                other_rule.id.not_in(assignment_ids),
            )
            .exists()
        )
        songs = await self.session.scalars(
            select(member.track_id)
            .distinct()
            .join(rule, rule.id == member.assignment_id)
            .join(
                DBTrackPreference,
                and_(
                    DBTrackPreference.track_id == member.track_id,
                    DBTrackPreference.user_id == user_id,
                    DBTrackPreference.state == rule.action_value,
                    DBTrackPreference.source == "playlist_assignment",
                ),
            )
            .where(
                rule.user_id == user_id,
                rule.id.in_(assignment_ids),
                rule.action_type == "set_preference",
                ~given_by_another,
            )
        )
        return list(songs)

    @db_operation("remove_assignment")
    async def remove_assignment(self, assignment_id: UUID, *, user_id: str) -> bool:
        result = await self.session.execute(
            update(self.model_class)
            .where(
                self.model_class.id == assignment_id,
                self.model_class.user_id == user_id,
                self.model_class.removed_at.is_(None),
            )
            .values(removed_at=datetime.now(UTC))
            .returning(self.model_class.id)
        )
        return result.scalar_one_or_none() is not None

    @db_operation("restore_assignment")
    async def restore_assignment(
        self, assignment_id: UUID, *, user_id: str
    ) -> RestoredRule | None:
        stmt = self.select().where(
            self.model_class.id == assignment_id,
            self.model_class.user_id == user_id,
        )
        row = await self.session.scalar(stmt)
        if row is None:
            return None
        rule = await self.mapper.to_domain(row)
        try:
            async with self.session.begin_nested():
                _ = await self.session.execute(
                    update(self.model_class)
                    .where(
                        self.model_class.id == assignment_id,
                        self.model_class.user_id == user_id,
                    )
                    .values(removed_at=None)
                )
        except IntegrityError:
            # Only the two indexes of the rules that aren't removed can refuse it.
            [taken] = await self.find_by([
                self.model_class.user_id == user_id,
                self.model_class.connector_playlist_id == rule.connector_playlist_id,
                self.model_class.action_type == rule.action_type,
                self.model_class.removed_at.is_(None),
                or_(
                    self.model_class.action_type == "set_preference",
                    self.model_class.action_value == rule.action_value,
                ),
            ])
            return RestoredRule(asked=rule, standing=taken)
        return RestoredRule(asked=rule, standing=rule)

    @db_operation("get_handled_songs")
    async def get_handled_songs(
        self, assignment_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, dict[UUID, datetime]]:
        if not assignment_ids:
            return {}
        member = DBPlaylistAssignmentMember
        rows = await self.session.execute(
            select(
                member.assignment_id,
                member.track_id,
                func.coalesce(member.added_at, member.synced_at),
            ).where(member.assignment_id.in_(assignment_ids), member.user_id == user_id)
        )
        handled: dict[UUID, dict[UUID, datetime]] = {}
        for rule, song, added_at in rows:
            handled.setdefault(rule, {})[song] = added_at
        return handled

    @db_operation("record_run")
    async def record_run(
        self,
        assignment_ids: Sequence[UUID],
        handled: Sequence[PlaylistAssignmentMember],
        *,
        at: datetime,
        playlist_name: str,
        user_id: str,
    ) -> None:
        if handled:
            rows: list[dict[str, object]] = [
                {
                    "id": m.id,
                    "user_id": user_id,
                    "assignment_id": m.assignment_id,
                    "track_id": m.track_id,
                    "synced_at": m.synced_at,
                    "added_at": m.added_at,
                }
                for m in handled
            ]
            self._add_timestamps(rows)
            insert = pg_insert(DBPlaylistAssignmentMember)
            _ = await insert_rows(
                self.session,
                insert.on_conflict_do_update(
                    index_elements=["assignment_id", "track_id"],
                    set_={
                        name: insert.excluded[name]
                        for name in ("synced_at", "added_at", "updated_at")
                    },
                ).returning(DBPlaylistAssignmentMember.id),
                rows,
            )
        _ = await self.session.execute(
            update(self.model_class)
            .where(
                self.model_class.id.in_(assignment_ids),
                self.model_class.user_id == user_id,
            )
            .values(last_run_at=at, unreadable_since=None, playlist_name=playlist_name)
        )

    @db_operation("mark_unreadable")
    async def mark_unreadable(
        self, connector_playlist_id: UUID, *, at: datetime, user_id: str
    ) -> None:
        _ = await self.session.execute(
            update(self.model_class)
            .where(
                self.model_class.connector_playlist_id == connector_playlist_id,
                self.model_class.user_id == user_id,
                self.model_class.removed_at.is_(None),
                self.model_class.unreadable_since.is_(None),
            )
            .values(unreadable_since=at)
        )
