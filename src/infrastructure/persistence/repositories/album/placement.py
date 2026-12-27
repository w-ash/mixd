"""Album membership over stored rows: place tracks, find albums that are one, join them.

Not part of the package's exports. It reads connector tracks, whose own
repository writes connector albums through this package.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from itertools import starmap
from typing import cast
from uuid import UUID

from attrs import evolve
from sqlalchemy import (
    ColumnElement,
    Text,
    and_,
    cast as sa_cast,
    exists,
    false,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    UUID as PGUUID,
    aggregate_order_by,
    distinct_on,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.playlist import MUSICBRAINZ_CONNECTOR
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
    fill_album_facts_sql,
)
from src.infrastructure.persistence.database.live_rows import live_only
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumMapping,
    DBConnectorAlbum,
    DBConnectorArtist,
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
from src.infrastructure.persistence.repositories.album.mapper import (
    AlbumMapper,
    ConnectorAlbumMapper,
)
from src.infrastructure.persistence.repositories.base_repo import rows_affected
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.track.connector import (
    ConnectorTrackMapper,
)
from src.infrastructure.persistence.repositories.track.mapper import (
    CREDIT_LOADER,
    TrackMapper,
)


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
        # Only the rows that the statements below can link, because this locks
        # them. The table is global, so in the order that every other batch takes.
        stored = DBConnectorTrack.raw_metadata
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
                    func.nullif(
                        func.coalesce(
                            func.jsonb_extract_path_text(stored, "album", "id"),
                            func.jsonb_extract_path_text(stored, "album_id"),
                        ),
                        "",
                    ).is_not(None),
                    # The dump of a relinked track describes another id.
                    func.coalesce(
                        func.jsonb_extract_path_text(stored, "id"),
                        DBConnectorTrack.connector_track_identifier,
                    )
                    == DBConnectorTrack.connector_track_identifier,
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
        linked = rows_affected(
            await self.session.execute(text(backfill_connector_track_albums_sql()), ids)
        )
        named = await self.session.scalars(
            select(DBConnectorTrack.connector_album_id)
            .where(
                DBConnectorTrack.id.in_(unlinked),
                DBConnectorTrack.connector_album_id.is_not(None),
            )
            .distinct()
        )
        _ = await self.fill_stored_facts([i for i in named if i is not None])
        return linked

    @db_operation("fill_stored_facts")
    async def fill_stored_facts(self, connector_album_ids: Sequence[UUID]) -> int:
        """Copy what the stored payloads state into the empty columns for it."""
        if not connector_album_ids:
            return 0
        return rows_affected(
            await self.session.execute(
                text(fill_album_facts_sql()),
                {"connector_album_ids": list(connector_album_ids)},
            )
        )

    @db_operation("list_unplaced_tracks")
    async def list_unplaced_tracks(
        self, *, user_id: str, track_ids: Sequence[UUID] | None = None
    ) -> list[UnplacedTrack]:
        """The tracks on no album that a service puts on one of its albums."""
        rows = await self.session.execute(
            select(DBConnectorTrack.id, DBConnectorAlbum.id)
            .join(
                DBTrackMapping,
                DBTrackMapping.connector_track_id == DBConnectorTrack.id,
            )
            .join(DBTrack, DBTrack.id == DBTrackMapping.track_id)
            .join(
                DBConnectorAlbum,
                DBConnectorAlbum.id == DBConnectorTrack.connector_album_id,
            )
            .where(
                _unplaced(user_id, track_ids),
                DBTrackMapping.user_id == user_id,
                live_only(DBTrackMapping),
                DBTrackMapping.connector_name != MUSICBRAINZ_CONNECTOR,
            )
            .ext(distinct_on(DBTrackMapping.track_id))
            .order_by(
                DBTrackMapping.track_id,
                DBTrackMapping.is_primary.desc(),
                # NULL for each of its records when the track names no album.
                (
                    func.lower(DBConnectorAlbum.title) == func.lower(DBTrack.album)
                ).desc(),
                DBTrackMapping.confidence.desc(),
                DBTrackMapping.id,
            )
        )
        return sorted(
            starmap(UnplacedTrack, rows),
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
                    album_facts=(await ConnectorAlbumMapper.to_domain(album)).facts,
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

    @db_operation("find_by_barcodes")
    async def find_by_barcodes(
        self, barcodes: Sequence[str], *, user_id: str
    ) -> list[ShelvedAlbum]:
        """The user's albums that are mapped to an edition with one of these barcodes."""
        if not barcodes:
            return []
        on_one = (
            select(DBAlbumMapping.album_id)
            .join(
                DBConnectorAlbum,
                DBConnectorAlbum.id == DBAlbumMapping.connector_album_id,
            )
            .where(
                DBAlbumMapping.user_id == user_id,
                DBConnectorAlbum.barcode.in_(barcodes),
            )
        )
        return await self._shelved(DBAlbum.id.in_(on_one), user_id=user_id)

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
        editions = await self._service_editions(album_ids, user_id=user_id)
        line_ups = await self._line_ups(album_ids, user_id=user_id)
        artist_ids = await self._track_artist_ids(editions)
        return [
            ShelvedAlbum(
                album=await AlbumMapper.to_domain(row),
                created_at=row.created_at,
                tracks=line_ups.get(row.id, (0, ()))[0],
                editions=tuple(editions.get(row.id, ())),
                line_up=line_ups.get(row.id, (0, ()))[1],
                track_artist_ids=frozenset(artist_ids.get(row.id, ())),
            )
            for row in rows
        ]

    async def _service_editions(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, list[ConnectorAlbum]]:
        """The service albums mapped to each album, with their own credits."""
        rows = (
            await self.session.execute(
                select(DBAlbumMapping.album_id, DBConnectorAlbum)
                .join(
                    DBConnectorAlbum,
                    DBConnectorAlbum.id == DBAlbumMapping.connector_album_id,
                )
                .where(
                    DBAlbumMapping.album_id.in_(album_ids),
                    DBAlbumMapping.user_id == user_id,
                    DBAlbumMapping.connector_name != MUSICBRAINZ_CONNECTOR,
                )
                .order_by(DBAlbumMapping.id)
            )
        ).all()
        credits = await self.albums.connector_credits({record.id for _, record in rows})
        editions: dict[UUID, list[ConnectorAlbum]] = {}
        for album_id, record in rows:
            editions.setdefault(album_id, []).append(
                evolve(
                    await ConnectorAlbumMapper.to_domain(record),
                    artists=credits.get(record.id, ()),
                )
            )
        return editions

    async def _line_ups(
        self, album_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, tuple[int, tuple[str, ...]]]:
        """Each album's track count, and the credit if all of its tracks share one."""
        names = func.array_agg(
            aggregate_order_by(DBTrackArtist.credited_name, DBTrackArtist.position),
            type_=ARRAY(Text()),
        )
        credited = (
            select(DBTrack.album_id, names.label("names"))
            .outerjoin(
                DBTrackArtist,
                and_(
                    DBTrackArtist.track_id == DBTrack.id,
                    DBTrackArtist.user_id == user_id,
                ),
            )
            .where(DBTrack.album_id.in_(album_ids), DBTrack.user_id == user_id)
            .group_by(DBTrack.id)
            .subquery()
        )
        rows = await self.session.execute(
            select(
                cast("ColumnElement[UUID]", credited.c.album_id),
                func.count(),
                func.count(credited.c.names.distinct()),
                cast(
                    "ColumnElement[list[str | None]]",
                    func.min(credited.c.names, type_=ARRAY(Text())),
                ),
            ).group_by(credited.c.album_id)
        )
        return {
            album_id: (
                tracks,
                # A track without a credit has a line-up of one NULL.
                tuple(name for name in line_up if name) if line_ups == 1 else (),
            )
            for album_id, tracks, line_ups, line_up in rows
        }

    async def _track_artist_ids(
        self, editions: Mapping[UUID, Sequence[ConnectorAlbum]]
    ) -> dict[UUID, set[tuple[str, str]]]:
        """The services' ids of the primary artists on each album's editions."""
        album_of = {
            edition.id: album_id
            for album_id, held in editions.items()
            for edition in held
        }
        rows = await self.session.execute(
            select(
                DBConnectorTrack.connector_album_id,
                DBConnectorArtist.connector_name,
                DBConnectorArtist.connector_artist_identifier,
            )
            .join(
                DBConnectorTrackArtist,
                and_(
                    DBConnectorTrackArtist.connector_track_id == DBConnectorTrack.id,
                    DBConnectorTrackArtist.position == 0,
                ),
            )
            .join(
                DBConnectorArtist,
                DBConnectorArtist.id == DBConnectorTrackArtist.connector_artist_id,
            )
            .where(DBConnectorTrack.connector_album_id.in_(album_of))
            .distinct()
        )
        artist_ids: dict[UUID, set[tuple[str, str]]] = {}
        for record_id, connector, identifier in rows:
            if record_id is not None:
                artist_ids.setdefault(album_of[record_id], set()).add((
                    connector,
                    identifier,
                ))
        return artist_ids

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

    @db_operation("release_track")
    async def release_track(
        self,
        track_id: UUID,
        *,
        left_by: UUID,
        mapped_at: datetime | None,
        user_id: str,
    ) -> None:
        """Take a track off the album that a service record took away with it."""
        track = [DBTrack.id == track_id, DBTrack.user_id == user_id]
        # The keys that the play resolver stores are all that a play states.
        copied_the_name = (
            and_(
                DBConnectorTrack.connector_name == "lastfm",
                func.jsonb_exists(DBConnectorTrack.raw_metadata, "track_name"),
                DBConnectorTrack.created_at > mapped_at,
            )
            if mapped_at is not None
            else false()
        )
        still_named = (
            exists()
            .where(
                DBTrackMapping.track_id == DBTrack.id,
                DBTrackMapping.user_id == user_id,
                live_only(DBTrackMapping),
                DBConnectorTrack.id == DBTrackMapping.connector_track_id,
                func.lower(DBConnectorTrack.album) == func.lower(DBTrack.album),
                ~copied_the_name,
            )
            .correlate(DBTrack)
        )
        _ = await self.session.execute(
            update(DBTrack)
            .where(
                *track,
                func.lower(DBTrack.album)
                == select(func.lower(DBConnectorTrack.album))
                .where(DBConnectorTrack.id == left_by)
                .scalar_subquery(),
                ~still_named,
            )
            .values(album=None, updated_at=datetime.now(UTC))
            .execution_options(synchronize_session="fetch")
        )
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
        _ = await self.session.execute(
            update(DBTrack)
            .where(*track, DBTrack.album_id.is_not(None), ~supported)
            .values(album_id=None, updated_at=datetime.now(UTC))
            .execution_options(synchronize_session="fetch")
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
