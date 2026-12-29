"""Repository for playlist assignment persistence."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
    PlaylistRuleSummary,
)
from src.infrastructure.persistence.database.models import (
    DBConnectorPlaylist,
    DBPlaylistAssignment,
    DBPlaylistAssignmentMember,
)
from src.infrastructure.persistence.repositories._shared.values import (
    in_batch,
    insert_rows,
)
from src.infrastructure.persistence.repositories.base_repo import BaseRepository
from src.infrastructure.persistence.repositories.mappers import SimpleMapperFactory
from src.infrastructure.persistence.repositories.playlist.connector import seen_by
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

logger = get_logger(__name__)

PlaylistAssignmentMapper = SimpleMapperFactory.create(
    DBPlaylistAssignment, PlaylistAssignment
)
PlaylistAssignmentMemberMapper = SimpleMapperFactory.create(
    DBPlaylistAssignmentMember, PlaylistAssignmentMember
)


class PlaylistAssignmentRepository(
    BaseRepository[DBPlaylistAssignment, PlaylistAssignment]
):
    """Repository for playlist assignments + their member snapshots."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(
            session=session,
            model_class=DBPlaylistAssignment,
            mapper=PlaylistAssignmentMapper(),
        )
        self._member_mapper = PlaylistAssignmentMemberMapper()

    @db_operation("list_for_user")
    async def list_for_user(
        self, *, user_id: str, for_update: bool = False
    ) -> list[PlaylistAssignment]:
        stmt = (
            self
            .select()
            .where(self.model_class.user_id == user_id)
            .order_by(self.model_class.id)
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return await self.mapper.map_collection(await self._execute_query(stmt))

    @db_operation("list_summaries")
    async def list_summaries(self, *, user_id: str) -> list[PlaylistRuleSummary]:
        """All rules with their playlist. One that the user can't see has no name."""
        seen = seen_by(user_id)
        songs = (
            select(func.count())
            .where(DBPlaylistAssignmentMember.assignment_id == self.model_class.id)
            .scalar_subquery()
        )
        name = case(
            (seen, DBConnectorPlaylist.name),
            else_=DBConnectorPlaylist.connector_playlist_identifier,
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
            .where(self.model_class.user_id == user_id)
            .order_by(
                DBConnectorPlaylist.connector_name,
                func.lower(name),
                self.model_class.connector_playlist_id,
                self.model_class.action_type.desc(),
                self.model_class.action_value,
            )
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
                    accessible=accessible,
                )
            )
        return summaries

    @db_operation("list_for_ids")
    async def list_for_ids(
        self, assignment_ids: Sequence[UUID], *, user_id: str
    ) -> list[PlaylistAssignment]:
        if not assignment_ids:
            return []
        return await self.find_by([
            self.model_class.user_id == user_id,
            self.model_class.id.in_(assignment_ids),
        ])

    @db_operation("list_for_connector_playlist")
    async def list_for_connector_playlist(
        self, connector_playlist_id: UUID, *, user_id: str
    ) -> list[PlaylistAssignment]:
        return await self.find_by([
            self.model_class.user_id == user_id,
            self.model_class.connector_playlist_id == connector_playlist_id,
        ])

    @db_operation("create_assignments")
    async def create_assignments(
        self, assignments: Sequence[PlaylistAssignment], *, user_id: str
    ) -> list[PlaylistAssignment]:
        """Insert the rules that are not there yet, and give those.

        A new rating takes the place of another rating on its playlist. Where another
        request made one at the same time, that one stays.
        """
        if not assignments:
            return []
        ratings = [
            (a.connector_playlist_id, a.action_value)
            for a in assignments
            if a.action_type == "set_preference"
        ]
        if ratings:
            _ = await self.session.execute(
                delete(self.model_class).where(
                    self.model_class.user_id == user_id,
                    self.model_class.action_type == "set_preference",
                    self.model_class.connector_playlist_id.in_([
                        playlist for playlist, _ in ratings
                    ]),
                    ~in_batch(
                        [
                            self.model_class.connector_playlist_id,
                            self.model_class.action_value,
                        ],
                        ratings,
                    ),
                )
            )

        entities: list[dict[str, object]] = [
            {
                "id": a.id,
                "user_id": user_id,
                "connector_playlist_id": a.connector_playlist_id,
                "action_type": a.action_type,
                "action_value": a.action_value,
                "only_songs_added_later": a.only_songs_added_later,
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

    @db_operation("delete_assignment")
    async def delete_assignment(self, assignment_id: UUID, *, user_id: str) -> bool:
        stmt = (
            delete(self.model_class)
            .where(
                self.model_class.id == assignment_id,
                self.model_class.user_id == user_id,
            )
            .returning(self.model_class.id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    @db_operation("get_members_for_assignments")
    async def get_members_for_assignments(
        self, assignment_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, list[PlaylistAssignmentMember]]:
        """Batch-load member snapshots for many assignments in one query.

        Returns ``{assignment_id: [members]}`` — assignments with no members
        are absent from the result.
        """
        if not assignment_ids:
            return {}
        stmt = select(DBPlaylistAssignmentMember).where(
            DBPlaylistAssignmentMember.assignment_id.in_(assignment_ids),
            DBPlaylistAssignmentMember.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        grouped: dict[UUID, list[PlaylistAssignmentMember]] = {}
        for row in result.scalars().all():
            member = await self._member_mapper.to_domain(row)
            grouped.setdefault(member.assignment_id, []).append(member)
        return grouped

    @db_operation("record_run")
    async def record_run(
        self,
        assignment_ids: Sequence[UUID],
        *,
        joined: Sequence[PlaylistAssignmentMember],
        left: Sequence[PlaylistAssignmentMember],
        at: datetime,
        user_id: str,
    ) -> None:
        """Store that these rules ran, and which songs came and went."""
        if left:
            _ = await self.session.execute(
                delete(DBPlaylistAssignmentMember).where(
                    DBPlaylistAssignmentMember.user_id == user_id,
                    in_batch([DBPlaylistAssignmentMember.id], [(m.id,) for m in left]),
                )
            )
        if joined:
            rows: list[dict[str, object]] = [
                {
                    "id": m.id,
                    "user_id": user_id,
                    "assignment_id": m.assignment_id,
                    "track_id": m.track_id,
                    "synced_at": m.synced_at,
                }
                for m in joined
            ]
            self._add_timestamps(rows)
            _ = await insert_rows(
                self.session,
                pg_insert(DBPlaylistAssignmentMember).returning(
                    DBPlaylistAssignmentMember.id
                ),
                rows,
            )
        _ = await self.session.execute(
            update(self.model_class)
            .where(
                self.model_class.id.in_(assignment_ids),
                self.model_class.user_id == user_id,
            )
            .values(last_run_at=at)
        )
