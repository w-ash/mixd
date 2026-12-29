"""Connector playlist repository implementation."""

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID

from attrs import evolve
from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    delete,
    exists,
    func,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.config.constants import PlaylistConstants
from src.domain.entities import ConnectorPlaylist
from src.domain.entities.playlist import (
    ConnectorPlaylistLabel,
    ConnectorPlaylistSummary,
)
from src.domain.entities.shared import JsonDict
from src.domain.exceptions import PlaylistBusyError
from src.domain.repositories.errors import LOCK_NOT_AVAILABLE, postgres_sqlstate
from src.infrastructure.persistence.database.models import (
    DBConnectorPlaylist,
    DBUserConnectorPlaylist,
)
from src.infrastructure.persistence.repositories._shared.advisory_lock import (
    advisory_lock_keys,
    take_advisory_lock,
)
from src.infrastructure.persistence.repositories.base_repo import BaseRepository
from src.infrastructure.persistence.repositories.playlist.mapper import (
    ConnectorPlaylistMapper,
    ConnectorPlaylistSummaryRow,
)
from src.infrastructure.persistence.repositories.repo_decorator import db_operation

# Create module logger
logger = get_logger(__name__)


@contextmanager
def _busy_if_locked() -> Generator[None]:
    """Say that another run writes, where the database says that a wait was too long."""
    try:
        yield
    except Exception as error:
        if postgres_sqlstate(error) == LOCK_NOT_AVAILABLE:
            raise PlaylistBusyError from error
        raise


def seen_by(user_id: str, *conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    """Match the cached playlists that the user's own account has shown them."""
    return exists().where(
        DBUserConnectorPlaylist.connector_playlist_id == DBConnectorPlaylist.id,
        DBUserConnectorPlaylist.user_id == user_id,
        *conditions,
    )


class ConnectorPlaylistRepository(
    BaseRepository[DBConnectorPlaylist, ConnectorPlaylist]
):
    """Repository for connector playlist operations.

    The playlists are a cache that all users share. ``user_connector_playlists``
    records who has seen which one.
    """

    def __init__(self, session: AsyncSession) -> None:
        """Initialize repository with session and mapper."""
        super().__init__(
            session=session,
            model_class=DBConnectorPlaylist,
            mapper=ConnectorPlaylistMapper(),
        )

    @db_operation("upsert_model")
    async def upsert_model(
        self, connector_playlist: ConnectorPlaylist, *, user_id: str
    ) -> ConnectorPlaylist:
        """Upsert a connector playlist that the user's account returned.

        Without ``tracks_known`` only the metadata is written: the shared row
        keeps the tracks and the snapshot that another user's fetch cached.

        Args:
            connector_playlist: Complete domain model to persist
            user_id: User whose account returned the playlist

        Returns:
            The same playlist with its stored ID, never another user's tracks
        """
        # Use lookup by connector name and ID
        lookup_attrs = {
            "connector_name": connector_playlist.connector_name,
            "connector_playlist_identifier": connector_playlist.connector_playlist_identifier,
        }

        # Convert domain model to dict for database
        db_model = self.mapper.to_db(connector_playlist)

        # Extract create attributes from the DB model
        create_attrs = {
            attr: getattr(db_model, attr)
            for attr in [
                "name",
                "description",
                "owner",
                "owner_id",
                "is_public",
                "collaborative",
                "follower_count",
                "cover_url",
                "track_count",
                "can_add",
                "raw_metadata",
                "last_updated",
                *(("items", "snapshot_id") if connector_playlist.tracks_known else ()),
            ]
        }

        # Another run can be storing the same playlist.
        with _busy_if_locked():
            stored = await self.upsert(
                lookup_attrs=lookup_attrs,
                create_attrs=create_attrs,
            )
            await self._record_seen(
                [stored.id],
                user_id=user_id,
                set_={
                    "tracks_snapshot_id": connector_playlist.snapshot_id
                    if connector_playlist.tracks_known
                    else None
                },
            )
        return evolve(connector_playlist, id=stored.id)

    async def _record_seen(
        self,
        connector_playlist_ids: Sequence[UUID],
        *,
        user_id: str,
        set_: Mapping[str, object],
    ) -> None:
        """Record that the user's account returned these playlists.

        A row that exists keeps every column that ``set_`` does not name.
        """
        if not connector_playlist_ids:
            return
        rows: list[dict[str, object]] = [
            {
                "user_id": user_id,
                "connector_playlist_id": cp_id,
                "listed": False,
                **set_,
            }
            for cp_id in connector_playlist_ids
        ]
        self._add_timestamps(rows)
        stmt = pg_insert(DBUserConnectorPlaylist).values(rows)
        await self.session.execute(
            stmt.on_conflict_do_update(
                constraint="uq_user_connector_playlists_pair",
                set_={**set_, "updated_at": stmt.excluded.updated_at},
            )
        )

    @db_operation("replace_user_listing")
    async def replace_user_listing(
        self,
        connector: str,
        connector_playlists: Sequence[ConnectorPlaylist],
        *,
        user_id: str,
    ) -> None:
        """Make this the complete set of playlists that the user's account lists.

        A listing has no tracks, so the cached ``items`` stay as they are. The
        ``snapshot_id`` that dates them becomes NULL when the listing has another
        one. On a new row they are empty and NULL. The next read of the tracks
        then asks the service.
        """
        # Listings of two users overlap. One row order for all prevents deadlocks.
        connector_playlists = sorted(
            connector_playlists, key=lambda cp: cp.connector_playlist_identifier
        )
        entities = [
            ConnectorPlaylistMapper.to_values_dict(cp) for cp in connector_playlists
        ]
        for entity in entities:
            del entity["items"], entity["snapshot_id"]
        with _busy_if_locked():
            await self.bulk_upsert(
                entities,
                lookup_keys=["connector_name", "connector_playlist_identifier"],
                return_models=False,
            )
        versions = [
            (cp.connector_playlist_identifier, cp.snapshot_id)
            for cp in connector_playlists
            if cp.snapshot_id is not None
        ]
        if versions:
            await self.session.execute(
                update(DBConnectorPlaylist)
                .where(
                    DBConnectorPlaylist.connector_name == connector,
                    DBConnectorPlaylist.connector_playlist_identifier.in_([
                        identifier for identifier, _ in versions
                    ]),
                    tuple_(
                        DBConnectorPlaylist.connector_playlist_identifier,
                        DBConnectorPlaylist.snapshot_id,
                    ).not_in(versions),
                )
                .values(snapshot_id=None)
            )
        # Only the ids: the rows carry every cached track.
        listed_ids = (
            await self.session.scalars(
                select(DBConnectorPlaylist.id).where(
                    DBConnectorPlaylist.connector_name == connector,
                    DBConnectorPlaylist.connector_playlist_identifier.in_([
                        cp.connector_playlist_identifier for cp in connector_playlists
                    ]),
                )
            )
        ).all()
        await self._record_seen(listed_ids, user_id=user_id, set_={"listed": True})
        await self.session.execute(
            delete(DBUserConnectorPlaylist).where(
                DBUserConnectorPlaylist.user_id == user_id,
                DBUserConnectorPlaylist.listed,
                DBUserConnectorPlaylist.connector_playlist_id.in_(
                    select(DBConnectorPlaylist.id).where(
                        DBConnectorPlaylist.connector_name == connector
                    )
                ),
                DBUserConnectorPlaylist.connector_playlist_id.not_in(listed_ids),
            )
        )

    @db_operation("has_user_listing")
    async def has_user_listing(self, connector: str, *, user_id: str) -> bool:
        """Tell whether the cache holds a listing of the user's account."""
        stmt = select(
            exists().where(
                DBUserConnectorPlaylist.user_id == user_id,
                DBUserConnectorPlaylist.listed,
                DBUserConnectorPlaylist.connector_playlist_id == DBConnectorPlaylist.id,
                DBConnectorPlaylist.connector_name == connector,
            )
        )
        return bool(await self.session.scalar(stmt))

    @db_operation("has_seen")
    async def has_seen(self, connector_playlist_id: UUID, *, user_id: str) -> bool:
        """Tell whether the user's own account has shown them this playlist."""
        stmt = select(
            exists().where(
                DBUserConnectorPlaylist.user_id == user_id,
                DBUserConnectorPlaylist.connector_playlist_id == connector_playlist_id,
            )
        )
        return bool(await self.session.scalar(stmt))

    @db_operation("record_write")
    async def record_write(
        self,
        connector_playlist: ConnectorPlaylist,
        entries: int | None,
        *,
        user_id: str,
    ) -> None:
        """Store how many entries a playlist has after a write of mixd's."""
        stored = await self.upsert_model(
            evolve(
                connector_playlist, items=[], tracks_known=False, track_count=entries
            ),
            user_id=user_id,
        )
        await self._record_seen(
            [stored.id],
            user_id=user_id,
            set_={"written_count": entries, "written_at": datetime.now(UTC)},
        )

    @db_operation("entries_written")
    async def entries_written(
        self, connector: str, identifier: str, *, since: datetime, user_id: str
    ) -> int | None:
        """How many entries a playlist had after mixd's last write, if one is so new."""
        return await self.session.scalar(
            select(DBUserConnectorPlaylist.written_count).where(
                self._is(connector, identifier, user_id),
                DBUserConnectorPlaylist.written_at >= since,
            )
        )

    @db_operation("has_stored_songs")
    async def has_stored_songs(
        self, connector: str, identifier: str, *, user_id: str
    ) -> bool:
        """Whether mixd has read songs of a playlist, or put some there."""
        return bool(
            await self.session.scalar(
                select(
                    exists().where(
                        self._is(connector, identifier, user_id),
                        or_(
                            DBUserConnectorPlaylist.written_count > 0,
                            func.jsonb_array_length(DBConnectorPlaylist.items) > 0,
                        ),
                    )
                )
            )
        )

    @staticmethod
    def _is(connector: str, identifier: str, user_id: str) -> ColumnElement[bool]:
        """Match one playlist, joined with what is recorded of it for the user."""
        return and_(
            DBUserConnectorPlaylist.user_id == user_id,
            DBUserConnectorPlaylist.connector_playlist_id == DBConnectorPlaylist.id,
            DBConnectorPlaylist.connector_name == connector,
            DBConnectorPlaylist.connector_playlist_identifier == identifier,
        )

    @db_operation("lock_for_write")
    async def lock_for_write(
        self, connector: str, identifier: str, *, user_id: str
    ) -> None:
        """Hold a service's playlist alone until the transaction ends."""
        await self._hold(f"{user_id}|{connector}|{identifier}")

    @db_operation("lock_for_read")
    async def lock_for_read(
        self, connector: str, identifier: str, *, user_id: str
    ) -> None:
        """Hold a service's playlist, with other readers, until the transaction ends."""
        await self._hold(f"{user_id}|{connector}|{identifier}", shared=True)

    async def _hold(self, playlist: str, *, shared: bool = False) -> None:
        with _busy_if_locked():
            await take_advisory_lock(
                self.session,
                advisory_lock_keys(PlaylistConstants.WRITE_LOCK_CLASS, playlist),
                shared=shared,
            )
        # The service can take longer than the database lets a transaction idle, and
        # the lock would go with the connection. The setting ends with the transaction.
        _ = await self.session.execute(
            text(
                "SELECT set_config('idle_in_transaction_session_timeout', :most, true)"
            ),
            {"most": PlaylistConstants.LONGEST_WRITE},
        )

    @db_operation("list_summaries_by_connector")
    async def list_summaries_by_connector(
        self, connector: str, *, user_id: str
    ) -> list[ConnectorPlaylistSummary]:
        """List the connector's cached playlists that the user has seen.

        An explicit column projection: the columns that a list shows plus
        ``jsonb_array_length(items)``, so the items array is counted in
        PostgreSQL and never transferred. ``items`` defaults to ``[]`` and is
        NOT NULL, so the length is always defined.
        """
        item_count: ColumnElement[int] = func.jsonb_array_length(
            DBConnectorPlaylist.items
        )
        # The projection exceeds select()'s typed overloads, which stop at ten
        # columns; the annotation restores the row shape ``to_summary`` unpacks.
        stmt: Select[*ConnectorPlaylistSummaryRow] = (
            select(
                DBConnectorPlaylist.id,
                DBConnectorPlaylist.connector_name,
                DBConnectorPlaylist.connector_playlist_identifier,
                DBConnectorPlaylist.name,
                DBConnectorPlaylist.description,
                DBConnectorPlaylist.owner,
                DBConnectorPlaylist.owner_id,
                DBConnectorPlaylist.is_public,
                DBConnectorPlaylist.collaborative,
                DBConnectorPlaylist.follower_count,
                DBConnectorPlaylist.cover_url,
                DBConnectorPlaylist.track_count,
                DBConnectorPlaylist.can_add,
                DBConnectorPlaylist.snapshot_id,
                DBConnectorPlaylist.last_updated,
                item_count.label("item_count"),
            )
            .where(DBConnectorPlaylist.connector_name == connector, seen_by(user_id))
            .order_by(DBConnectorPlaylist.name)
        )
        rows = (await self.session.execute(stmt)).all()
        return [ConnectorPlaylistMapper.to_summary(row) for row in rows]

    @db_operation("find_by_identifiers")
    async def find_by_identifiers(
        self, connector: str, identifiers: Sequence[str], *, user_id: str
    ) -> list[ConnectorPlaylist]:
        """Fetch the named playlists whose cached tracks the user's fetch returned."""
        if not identifiers:
            return []
        stmt = self.select().where(
            self.model_class.connector_name == connector,
            self.model_class.connector_playlist_identifier.in_(identifiers),
            seen_by(
                user_id,
                DBUserConnectorPlaylist.tracks_snapshot_id
                == DBConnectorPlaylist.snapshot_id,
            ),
        )
        db_entities = await self._execute_query(stmt)
        return [await self.mapper.to_domain(db) for db in db_entities]

    @db_operation("get_identifiers")
    async def get_identifiers(
        self, connector: str, ids: Sequence[UUID]
    ) -> dict[UUID, str]:
        """Map internal IDs to the connector's own identifiers."""
        stmt = select(
            DBConnectorPlaylist.id, DBConnectorPlaylist.connector_playlist_identifier
        ).where(
            DBConnectorPlaylist.connector_name == connector,
            DBConnectorPlaylist.id.in_(ids),
        )
        rows = (await self.session.execute(stmt)).tuples().all()
        return dict(rows)

    @db_operation("get_labels")
    async def get_labels(
        self, ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, ConnectorPlaylistLabel]:
        """Say what to call each playlist for the user, on any connector."""
        stmt: Select[UUID, str, str, str | None] = select(
            DBConnectorPlaylist.id,
            DBConnectorPlaylist.connector_name,
            DBConnectorPlaylist.connector_playlist_identifier,
            case((seen_by(user_id), DBConnectorPlaylist.name)),
        ).where(DBConnectorPlaylist.id.in_(ids))
        rows = (await self.session.execute(stmt)).all()
        return {
            cp_id: ConnectorPlaylistLabel(connector, identifier, name)
            for cp_id, connector, identifier, name in rows
        }

    @db_operation("get_raw_metadata")
    async def get_raw_metadata(
        self, connector: str, identifiers: Sequence[str], *, user_id: str
    ) -> dict[str, JsonDict]:
        """What the adapter stored of each playlist that the user has seen."""
        stmt = select(
            DBConnectorPlaylist.connector_playlist_identifier,
            DBConnectorPlaylist.raw_metadata,
        ).where(
            DBConnectorPlaylist.connector_name == connector,
            DBConnectorPlaylist.connector_playlist_identifier.in_(identifiers),
            seen_by(user_id),
        )
        rows = (await self.session.execute(stmt)).all()
        return dict(rows)

    @db_operation("find_seen_names")
    async def find_seen_names(
        self, connector: str, identifiers: Sequence[str], *, user_id: str
    ) -> dict[str, str]:
        """Map the connector's identifiers to names, for playlists the user has seen."""
        stmt = select(
            DBConnectorPlaylist.connector_playlist_identifier, DBConnectorPlaylist.name
        ).where(
            DBConnectorPlaylist.connector_name == connector,
            DBConnectorPlaylist.connector_playlist_identifier.in_(identifiers),
            seen_by(user_id),
        )
        rows = (await self.session.execute(stmt)).all()
        return dict(rows)

    @db_operation("forget")
    async def forget(
        self,
        connector: str,
        identifiers: Sequence[str] | None = None,
        *,
        user_id: str,
    ) -> None:
        """Withdraw the user's access to these cached playlists, or to all."""
        playlist_ids = select(DBConnectorPlaylist.id).where(
            DBConnectorPlaylist.connector_name == connector
        )
        if identifiers is not None:
            playlist_ids = playlist_ids.where(
                DBConnectorPlaylist.connector_playlist_identifier.in_(identifiers)
            )
        await self.session.execute(
            delete(DBUserConnectorPlaylist).where(
                DBUserConnectorPlaylist.user_id == user_id,
                DBUserConnectorPlaylist.connector_playlist_id.in_(playlist_ids),
            )
        )
