"""Playlist repository mappers for domain-persistence conversions."""

from collections.abc import Sequence
from datetime import datetime
from typing import override
from uuid import UUID

from attrs import define
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.interfaces import ORMOption

from src.config import get_logger
from src.domain.entities import (
    ConnectorPlaylist,
    ConnectorPlaylistItem,
    ConnectorTrackRef,
    Playlist,
    PlaylistEntry,
    Track,
    ensure_utc,
)
from src.domain.entities.playlist import ConnectorPlaylistSummary
from src.domain.entities.shared import JsonDict
from src.infrastructure.persistence.database.models import (
    DBConnectorPlaylist,
    DBConnectorTrack,
    DBPlaylist,
    DBPlaylistMapping,
    DBPlaylistTrack,
    DBTrack,
    DBTrackMapping,
)
from src.infrastructure.persistence.repositories._shared.connector_tracks import (
    db_artist_credits,
)
from src.infrastructure.persistence.repositories.mappers import BaseModelMapper

# Create module logger
logger = get_logger(__name__)

# Column order of the items-free connector-playlist projection. Declared here
# so the SELECT in ConnectorPlaylistRepository and ``to_summary``'s unpacking
# cannot drift apart.
type ConnectorPlaylistSummaryRow = tuple[
    UUID,
    str,
    str,
    str,
    str | None,
    str | None,
    str | None,
    bool,
    bool,
    int | None,
    str | None,
    int | None,
    bool,
    str | None,
    JsonDict,
    datetime,
    int,
]


@define(frozen=True, slots=True)
class PlaylistMapper(BaseModelMapper[DBPlaylist, Playlist]):
    """Bidirectional mapper between domain and persistence models."""

    @override
    @staticmethod
    def get_default_relationships() -> Sequence[ORMOption]:
        """Eager-load the full chain ``to_domain`` traverses.

        Single source of truth for both the explicit (``get_playlist_by_id`` via
        ``with_playlist_relationships``) and inherited (``get_by_id`` via
        ``with_default_relationships``) load paths. A deep ``selectinload`` chain so
        the mapper reads only materialized state and never lazy-loads.

        The ``track_artists`` rows load on every playlist read: a playlist
        feeds workflows, whose artist filters match on each credit's
        ``artist_id``.
        """
        return [
            selectinload(DBPlaylist.mappings).selectinload(
                DBPlaylistMapping.connector_playlist
            ),
            selectinload(DBPlaylist.tracks)
            .selectinload(DBPlaylistTrack.track)
            .options(
                selectinload(DBTrack.mappings).selectinload(
                    DBTrackMapping.connector_track
                ),
                selectinload(DBTrack.artist_credits),
            ),
        ]

    @override
    @staticmethod
    async def to_domain(db_model: DBPlaylist) -> Playlist:
        """Convert persistence model to domain entity.

        A pure transformation over eager-loaded state: every relationship is read
        through ``loaded_list``/``loaded_one`` (zero I/O), so this awaits nothing.
        ``get_default_relationships`` guarantees the chain is materialized; an
        unloaded relationship degrades to ``[]``/``None`` rather than emitting a
        lazy query.
        """
        playlist_entries: list[PlaylistEntry] = []

        # Tracks are ordered by their lexicographic sort_key.
        for pt in sorted(
            db_model.loaded_list(DBPlaylist.tracks, DBPlaylistTrack),
            key=lambda pt: pt.sort_key,
        ):
            # Unresolved membership (track_id NULL): preserve the position from
            # its display snapshot rather than dropping it. This is the read-side
            # half of "an imported playlist is always complete".
            if pt.track_id is None:
                ref = ConnectorTrackRef.from_metadata(pt.unresolved_metadata)
                if ref is not None:
                    playlist_entries.append(
                        PlaylistEntry(
                            id=pt.id,
                            track=None,
                            connector_track_ref=ref,
                            added_at=pt.added_at,
                        )
                    )
                continue

            track = pt.loaded_one(DBPlaylistTrack.track, DBTrack)
            if track is None:
                continue

            # Build connector_track_identifiers from the track's connector mappings.
            connector_track_identifiers: dict[str, str] = {}
            for m in track.loaded_list(DBTrack.mappings, DBTrackMapping):
                ct = m.loaded_one(DBTrackMapping.connector_track, DBConnectorTrack)
                if ct is not None:
                    connector_track_identifiers[ct.connector_name] = (
                        ct.connector_track_identifier
                    )

            credits = db_artist_credits(track)
            # Track._validate_artists raises on empty artists; skip silently so one
            # malformed track does not abort mapping the whole playlist.
            if not credits:
                continue

            domain_track = Track(
                id=track.id,
                version=track.version,
                user_id=track.user_id,
                title=track.title,
                artists=credits,
                album=track.album,
                album_id=track.album_id,
                duration_ms=track.duration_ms,
                release_date=ensure_utc(track.release_date),
                isrc=track.isrc,
                connector_track_identifiers=connector_track_identifiers,
            )

            # Only added_at is persisted; added_by would require a schema change.
            # Carry the DBPlaylistTrack PK as the entry's stable membership id so
            # identity-preserving reorder/remove can address this exact record.
            playlist_entries.append(
                PlaylistEntry(
                    id=pt.id,
                    track=domain_track,
                    added_at=pt.added_at,
                    added_by=None,
                )
            )

        # Build connector_playlist_identifiers from the playlist's connector mappings.
        connector_playlist_identifiers: dict[str, str] = {}
        for m in db_model.loaded_list(DBPlaylist.mappings, DBPlaylistMapping):
            cp = m.loaded_one(DBPlaylistMapping.connector_playlist, DBConnectorPlaylist)
            if cp is not None:
                connector_playlist_identifiers[m.connector_name] = (
                    cp.connector_playlist_identifier
                )

        return Playlist(
            id=db_model.id,
            name=db_model.name,
            user_id=db_model.user_id,
            description=db_model.description,
            entries=playlist_entries,
            connector_playlist_identifiers=connector_playlist_identifiers,
            updated_at=db_model.updated_at,
            track_count=len(playlist_entries),
        )

    @override
    @staticmethod
    def to_db(domain_model: Playlist) -> DBPlaylist:
        """Convert domain entity to persistence values."""
        playlist = DBPlaylist()
        playlist.id = domain_model.id
        playlist.user_id = domain_model.user_id
        playlist.name = domain_model.name
        playlist.description = domain_model.description
        # Complete count (resolved + unresolved) — the denormalized list-view count.
        playlist.track_count = len(domain_model.entries)
        return playlist


@define(frozen=True, slots=True)
class ConnectorPlaylistMapper(BaseModelMapper[DBConnectorPlaylist, ConnectorPlaylist]):
    """Maps between DBConnectorPlaylist and ConnectorPlaylist domain model."""

    @override
    @staticmethod
    async def to_domain(db_model: DBConnectorPlaylist) -> ConnectorPlaylist:
        """Convert DB connector playlist to domain model.

        ``db_model.items`` is a JSONB list[JsonDict] — each entry has the shape
        ``{"connector_track_identifier": str, "position": int, "added_at": str|None,
        "added_by_id": str|None, "extras": dict}``. JsonValue is a union, so each
        field is narrowed defensively at the boundary.
        """
        items: list[ConnectorPlaylistItem] = []
        for item_dict in db_model.items:
            ident = item_dict.get("connector_track_identifier")
            position = item_dict.get("position")
            if not isinstance(ident, str) or not isinstance(position, int):
                continue
            added_at = item_dict.get("added_at")
            added_by_id = item_dict.get("added_by_id")
            extras = item_dict.get("extras", {})
            items.append(
                ConnectorPlaylistItem(
                    connector_track_identifier=ident,
                    position=position,
                    added_at=added_at if isinstance(added_at, str) else None,
                    added_by_id=added_by_id if isinstance(added_by_id, str) else None,
                    extras=extras if isinstance(extras, dict) else {},
                )
            )

        return ConnectorPlaylist(
            id=db_model.id,
            connector_name=db_model.connector_name,
            connector_playlist_identifier=db_model.connector_playlist_identifier,
            name=db_model.name,
            description=db_model.description,
            owner=db_model.owner,
            owner_id=db_model.owner_id,
            is_public=db_model.is_public,
            collaborative=db_model.collaborative,
            follower_count=db_model.follower_count,
            cover_url=db_model.cover_url,
            track_count=db_model.track_count,
            can_add=db_model.can_add,
            raw_metadata=db_model.raw_metadata,
            snapshot_id=db_model.snapshot_id,
            items=items,
            tracks_known=bool(items) or db_model.track_count == 0,
            last_updated=db_model.last_updated,
        )

    @staticmethod
    def to_summary(row: ConnectorPlaylistSummaryRow) -> ConnectorPlaylistSummary:
        """Build a summary from an items-free column projection.

        Kept separate from ``to_domain``, which needs the ``items`` JSONB the
        projection deliberately leaves in the database.
        """
        (
            row_id,
            connector_name,
            connector_playlist_identifier,
            name,
            description,
            owner,
            owner_id,
            is_public,
            collaborative,
            follower_count,
            cover_url,
            track_count,
            can_add,
            snapshot_id,
            raw_metadata,
            last_updated,
            item_count,
        ) = row
        return ConnectorPlaylistSummary(
            id=row_id,
            connector_name=connector_name,
            connector_playlist_identifier=connector_playlist_identifier,
            name=name,
            description=description,
            owner=owner,
            owner_id=owner_id,
            is_public=is_public,
            collaborative=collaborative,
            follower_count=follower_count,
            cover_url=cover_url,
            track_count=track_count,
            can_add=can_add,
            snapshot_id=snapshot_id,
            raw_metadata=raw_metadata,
            last_updated=last_updated,
            item_count=item_count,
        )

    @staticmethod
    def to_values_dict(domain_model: ConnectorPlaylist) -> dict[str, object]:
        """Convert domain model to a column-name-keyed dict for bulk inserts.

        Single source of truth for the column → value mapping; ``to_db``
        now delegates here so a new field added on ``DBConnectorPlaylist``
        only needs to be threaded through one place.
        """
        return {
            "id": domain_model.id,
            "connector_name": domain_model.connector_name,
            "connector_playlist_identifier": domain_model.connector_playlist_identifier,
            "name": domain_model.name,
            "description": domain_model.description,
            "owner": domain_model.owner,
            "owner_id": domain_model.owner_id,
            "is_public": domain_model.is_public,
            "collaborative": domain_model.collaborative,
            "follower_count": domain_model.follower_count,
            "cover_url": domain_model.cover_url,
            "track_count": domain_model.track_count,
            "can_add": domain_model.can_add,
            "raw_metadata": domain_model.raw_metadata,
            "snapshot_id": domain_model.snapshot_id,
            "items": [
                {
                    "connector_track_identifier": item.connector_track_identifier,
                    "position": item.position,
                    "added_at": item.added_at,
                    "added_by_id": item.added_by_id,
                    "extras": item.extras,
                }
                for item in domain_model.items
            ],
            "last_updated": domain_model.last_updated,
        }

    @override
    @staticmethod
    def to_db(domain_model: ConnectorPlaylist) -> DBConnectorPlaylist:
        """Convert domain model to DB connector playlist."""
        return DBConnectorPlaylist(
            **ConnectorPlaylistMapper.to_values_dict(domain_model)
        )

    @override
    @staticmethod
    def get_default_relationships() -> list[str]:
        """Get default relationships to load for connector playlists."""
        return []
