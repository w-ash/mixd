"""Album membership over stored rows: place tracks, find albums that are one, join them.

Not part of the package's exports. It reads connector tracks, whose own
repository writes connector albums through this package.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Final, cast
from uuid import UUID

from attrs import evolve
from sqlalchemy import (
    Boolean,
    ColumnElement,
    Text,
    and_,
    cast as sa_cast,
    exists,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PGUUID, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from src.domain.entities.track import ConnectorTrack, Track
from src.domain.matching.album_resolution import (
    NamedTracks,
    ShelvedAlbum,
    placements_by_name,
    strip_edition_qualifiers,
)
from src.domain.repositories.album_placement import UnplacedTrack
from src.infrastructure.persistence.database.backfills import (
    backfill_connector_albums_sql,
    backfill_connector_track_albums_sql,
)
from src.infrastructure.persistence.database.live_rows import live_only
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumMapping,
    DBConnectorAlbum,
    DBConnectorTrack,
    DBConnectorTrackArtist,
    DBTrack,
    DBTrackArtist,
    DBTrackMapping,
)
from src.infrastructure.persistence.repositories._shared.values import uuid_pairs
from src.infrastructure.persistence.repositories.album.connector import (
    AlbumMappingRepository,
)
from src.infrastructure.persistence.repositories.album.core import AlbumRepository
from src.infrastructure.persistence.repositories.album.mapper import AlbumMapper
from src.infrastructure.persistence.repositories.base_repo import rows_affected
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.track.connector import (
    ConnectorTrackMapper,
)
from src.infrastructure.persistence.repositories.track.mapper import (
    CREDIT_LOADER,
    TrackMapper,
)

_MUSICBRAINZ: Final = "musicbrainz"


def _unplaced(user_id: str, track_ids: Sequence[UUID] | None) -> ColumnElement[bool]:
    """The user's tracks on no album."""
    unplaced = and_(DBTrack.user_id == user_id, DBTrack.album_id.is_(None))
    return unplaced if track_ids is None else and_(unplaced, DBTrack.id.in_(track_ids))


class AlbumPlacementRepository:
    """The placement half of album persistence, beside :class:`AlbumRepository`."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with the session of the unit of work."""
        self.session = session
        self.albums = AlbumRepository(session)

    # ── stored payloads ──────────────────────────────────────────────

    @db_operation("link_stored_albums")
    async def link_stored_albums(
        self, *, user_id: str, track_ids: Sequence[UUID] | None = None
    ) -> int:
        """Link the stored payloads of unplaced tracks to the album they name."""
        # The table is global, so the rows are locked in the order that every
        # other batch takes them.
        unlinked = (
            await self.session.scalars(
                select(DBConnectorTrack.id)
                .join(
                    DBTrackMapping,
                    DBTrackMapping.connector_track_id == DBConnectorTrack.id,
                )
                .join(DBTrack, DBTrack.id == DBTrackMapping.track_id)
                .where(
                    _unplaced(user_id, track_ids),
                    DBTrackMapping.user_id == user_id,
                    live_only(DBTrackMapping),
                    DBConnectorTrack.connector_album_id.is_(None),
                    func.jsonb_exists_any(
                        DBConnectorTrack.raw_metadata,
                        sa_cast(["album", "album_id"], ARRAY(Text())),
                    ),
                )
                .order_by(
                    DBConnectorTrack.connector_name,
                    DBConnectorTrack.connector_track_identifier.collate("C"),
                )
                .with_for_update(of=DBConnectorTrack, key_share=True)
            )
        ).all()
        if not unlinked:
            return 0
        ids = {"connector_track_ids": list(unlinked)}
        _ = await self.session.execute(text(backfill_connector_albums_sql()), ids)
        return rows_affected(
            await self.session.execute(text(backfill_connector_track_albums_sql()), ids)
        )

    @db_operation("list_unplaced_tracks")
    async def list_unplaced_tracks(
        self, *, user_id: str, track_ids: Sequence[UUID] | None = None
    ) -> list[UnplacedTrack]:
        """The tracks on no album that a service puts on one of its albums."""
        rows = await self.session.execute(
            select(DBConnectorTrack.id, DBConnectorTrack.connector_album_id)
            .join(
                DBTrackMapping,
                DBTrackMapping.connector_track_id == DBConnectorTrack.id,
            )
            .join(DBTrack, DBTrack.id == DBTrackMapping.track_id)
            .where(
                _unplaced(user_id, track_ids),
                DBTrackMapping.user_id == user_id,
                DBTrackMapping.is_primary.is_(True),
                live_only(DBTrackMapping),
                DBTrackMapping.connector_name != _MUSICBRAINZ,
                DBConnectorTrack.connector_album_id.is_not(None),
            )
            .ext(distinct_on(DBTrackMapping.track_id))
            .order_by(
                DBTrackMapping.track_id,
                DBTrackMapping.confidence.desc(),
                DBTrackMapping.id,
            )
        )
        return sorted(
            (
                UnplacedTrack(connector_track_id, connector_album_id)
                for connector_track_id, connector_album_id in rows
                if connector_album_id is not None
            ),
            key=lambda track: (track.connector_album_id, track.connector_track_id),
        )

    @db_operation("load_payloads")
    async def load_payloads(
        self, connector_track_ids: Sequence[UUID], *, user_id: str
    ) -> list[tuple[Track, ConnectorTrack]]:
        """The canonical and the stored payload of each connector track."""
        rows = (
            await self.session.execute(
                select(DBTrack, DBConnectorTrack)
                .join(DBTrackMapping, DBTrackMapping.track_id == DBTrack.id)
                .join(
                    DBConnectorTrack,
                    DBConnectorTrack.id == DBTrackMapping.connector_track_id,
                )
                .where(
                    DBConnectorTrack.id.in_(connector_track_ids),
                    DBTrack.user_id == user_id,
                    DBTrackMapping.user_id == user_id,
                    live_only(DBTrackMapping),
                )
                .order_by(DBConnectorTrack.id)
                .options(
                    *TrackMapper.get_default_relationships(),
                    CREDIT_LOADER,
                    joinedload(DBConnectorTrack.connector_album),
                    selectinload(DBConnectorTrack.artist_credits).joinedload(
                        DBConnectorTrackArtist.connector_artist
                    ),
                )
            )
        ).all()
        albums = {
            payload.connector_album.id: payload.connector_album
            for _, payload in rows
            if payload.connector_album is not None
        }
        credits = await self.albums.connector_credits(albums)
        pairs: list[tuple[Track, ConnectorTrack]] = []
        for track, payload in rows:
            converted = await ConnectorTrackMapper.to_domain(payload)
            if (album := payload.connector_album) is not None:
                converted = evolve(
                    converted,
                    album=album.title,
                    album_artists=credits.get(album.id, ()),
                    album_metadata=album.raw_metadata,
                )
            pairs.append((await TrackMapper.to_domain(track), converted))
        return pairs

    # ── by name ──────────────────────────────────────────────────────

    @db_operation("find_by_titles")
    async def find_by_titles(
        self, titles: Sequence[str], *, user_id: str
    ) -> list[ShelvedAlbum]:
        """The user's albums with one of these titles, whatever the case."""
        if not titles:
            return []
        # The database folds both sides, so that they are folded alike.
        named = func.unnest(sa_cast(list(titles), ARRAY(Text()))).column_valued("named")
        return await self._shelved(
            func.lower(DBAlbum.title).in_(select(func.lower(named))), user_id=user_id
        )

    @db_operation("find_by_release_groups")
    async def find_by_release_groups(
        self, mbids: Sequence[str], *, user_id: str
    ) -> list[ShelvedAlbum]:
        """The user's albums that are on one of these release groups."""
        if not mbids:
            return []
        return await self._shelved(
            DBAlbum.release_group_mbid.in_(mbids), user_id=user_id
        )

    async def _shelved(
        self, condition: ColumnElement[bool], *, user_id: str
    ) -> list[ShelvedAlbum]:
        """The user's albums that match, with what is known about each one."""
        rows = (
            await self.session.scalars(
                select(DBAlbum)
                .where(DBAlbum.user_id == user_id, condition)
                .order_by(DBAlbum.id)
                .options(*AlbumMapper.get_default_relationships())
                # A merge or an identity can have changed a row through Core.
                .execution_options(populate_existing=True)
            )
        ).all()
        if not rows:
            return []
        album_ids = [row.id for row in rows]
        on_album = {
            album_id: (count, only_title_track)
            for album_id, count, only_title_track in await self.session.execute(
                select(
                    DBAlbum.id,
                    func.count(),
                    # The SQL side of ``named_after``: the title is stripped.
                    func.bool_and(
                        func.starts_with(
                            func.lower(DBTrack.title), func.lower(DBAlbum.title)
                        ),
                        type_=Boolean(),
                    ),
                )
                .join(
                    DBTrack,
                    and_(DBTrack.album_id == DBAlbum.id, DBTrack.user_id == user_id),
                )
                .where(DBAlbum.id.in_(album_ids), DBAlbum.user_id == user_id)
                .group_by(DBAlbum.id)
            )
        }
        formats: dict[UUID, set[str]] = {}
        stated = cast(
            "ColumnElement[str | None]",
            func.lower(
                func.jsonb_extract_path_text(
                    DBConnectorAlbum.raw_metadata, "album_type"
                )
            ),
        )
        for album_id, service_format in await self.session.execute(
            select(DBAlbumMapping.album_id, stated)
            .join(
                DBConnectorAlbum,
                DBConnectorAlbum.id == DBAlbumMapping.connector_album_id,
            )
            .where(
                DBAlbumMapping.album_id.in_(album_ids),
                DBAlbumMapping.user_id == user_id,
                DBAlbumMapping.connector_name != _MUSICBRAINZ,
            )
            .distinct()
        ):
            if service_format:
                formats.setdefault(album_id, set()).add(service_format)
        return [
            ShelvedAlbum(
                album=await AlbumMapper.to_domain(row),
                created_at=row.created_at,
                tracks=on_album.get(row.id, (0, False))[0],
                service_formats=frozenset(formats.get(row.id, ())),
                only_title_track=on_album.get(row.id, (0, False))[1],
            )
            for row in rows
        ]

    @db_operation("list_named_only_tracks")
    async def list_named_only_tracks(
        self, *, user_id: str, track_ids: Sequence[UUID] | None = None
    ) -> list[NamedTracks]:
        """The tracks that name an album and are on none, by album and first credit."""
        rows = await self.session.execute(
            select(
                DBTrack.album,
                DBTrackArtist.credited_name,
                func.array_agg(DBTrack.id, type_=ARRAY(PGUUID(as_uuid=True))),
            )
            .join(
                DBTrackArtist,
                and_(
                    DBTrackArtist.track_id == DBTrack.id,
                    DBTrackArtist.position == 0,
                    DBTrackArtist.user_id == user_id,
                ),
            )
            .where(_unplaced(user_id, track_ids), DBTrack.album.regexp_match(r"\S"))
            .group_by(DBTrack.album, DBTrackArtist.credited_name)
        )
        return [
            NamedTracks(title=title, credit=credit, track_ids=tuple(ids))
            for title, credit, ids in rows
            if title is not None
        ]

    @db_operation("place_by_name")
    async def place_by_name(self, named: Sequence[NamedTracks], *, user_id: str) -> int:
        """Put each track on the one album that has the name it gives."""
        shelved = await self.find_by_titles(
            sorted({strip_edition_qualifiers(tracks.title) for tracks in named}),
            user_id=user_id,
        )
        return await self.albums.set_track_albums(
            placements_by_name(named, shelved), user_id=user_id
        )

    @db_operation("release_unsupported_tracks")
    async def release_unsupported_tracks(
        self, track_ids: Sequence[UUID], *, user_id: str
    ) -> int:
        """Take a track off its album when none of its services puts it there."""
        if not track_ids:
            return 0
        supported = (
            exists()
            .where(
                DBTrackMapping.track_id == DBTrack.id,
                DBTrackMapping.user_id == user_id,
                live_only(DBTrackMapping),
                DBConnectorTrack.id == DBTrackMapping.connector_track_id,
                DBAlbumMapping.connector_album_id
                == DBConnectorTrack.connector_album_id,
                DBAlbumMapping.user_id == user_id,
                DBAlbumMapping.album_id == DBTrack.album_id,
            )
            .correlate(DBTrack)
        )
        return rows_affected(
            await self.session.execute(
                update(DBTrack)
                .where(
                    DBTrack.id.in_(track_ids),
                    DBTrack.user_id == user_id,
                    DBTrack.album_id.is_not(None),
                    ~supported,
                )
                .values(album_id=None, updated_at=datetime.now(UTC))
                .execution_options(synchronize_session="fetch")
            )
        )

    @db_operation("merge")
    async def merge(self, joined: Mapping[UUID, UUID], *, user_id: str) -> None:
        """Make each album (key) part of another (value), and delete it."""
        if not joined:
            return
        # Stronger than ``lock``: a transaction that would put a track on one
        # of these albums waits too.
        _ = await self.session.execute(
            select(DBAlbum.id)
            .where(
                DBAlbum.id.in_({*joined, *joined.values()}), DBAlbum.user_id == user_id
            )
            .order_by(DBAlbum.id)
            .with_for_update()
        )
        await AlbumMappingRepository(self.session).move_to_owners(
            joined, user_id=user_id
        )
        moves = uuid_pairs("album_moves", "album_id", "kept_id", joined)
        leaving = (
            select(DBTrack.id, moves.c.kept_id)
            .join(moves, moves.c.album_id == DBTrack.album_id)
            .where(DBTrack.user_id == user_id)
            .order_by(DBTrack.id)
            .with_for_update(of=DBTrack, key_share=True)
            .cte("leaving")
        )
        _ = await self.session.execute(
            update(DBTrack)
            .where(DBTrack.id == leaving.c.id)
            .values(album_id=leaving.c.kept_id, updated_at=datetime.now(UTC))
            .execution_options(synchronize_session="fetch")
        )
        await self.albums.discard(sorted(joined), user_id=user_id)
