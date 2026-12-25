"""Canonical artist persistence: save, look up, list, enrich.

The listing, its paging and its totals are the shared
:class:`CanonicalRepository`, over the tracks that credit each artist. A listing
shows a group of artists as one, under its lead, and counts a song that credits
two of them once.
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final, cast, override
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Select,
    String,
    and_,
    column as sa_column,
    func,
    or_,
    select,
    union_all,
    update,
    values as sa_values,
)
from sqlalchemy.dialects.postgresql import (
    UUID as PGUUID,
    aggregate_order_by,
    insert as pg_insert,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.config import get_logger
from src.domain.entities.artist import Artist
from src.domain.entities.playlist import MUSICBRAINZ_CONNECTOR
from src.domain.entities.shared import SortKey
from src.domain.repositories.artist import (
    ARTIST_SORTS,
    DEFAULT_ARTIST_SORT,
    ArtistIdentity,
    ArtistListingPage,
    ArtistProfile,
    ArtistSortBy,
)
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistFavorite,
    DBArtistMapping,
    DBConnectorArtist,
    DBTrack,
    DBTrackArtist,
)
from src.infrastructure.persistence.repositories._shared.artist_groups import (
    shown_as,
    shown_with,
)
from src.infrastructure.persistence.repositories._shared.canonical import (
    AttachSortColumn,
    CanonicalRepository,
)
from src.infrastructure.persistence.repositories._shared.mapping import MappingColumns
from src.infrastructure.persistence.repositories._shared.values import (
    batch_table,
    insert_rows,
)
from src.infrastructure.persistence.repositories.artist.connector import (
    ARTIST_MAPPING_SHAPE,
)
from src.infrastructure.persistence.repositories.artist.favorites import (
    ArtistFavoriteRepository,
    favorite_leads,
)
from src.infrastructure.persistence.repositories.artist.mapper import ArtistMapper
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.track.library import in_library

logger = get_logger(__name__)


def _library_tracks(
    user_id: str, *, few: bool = False
) -> Select[UUID | None, UUID, int]:
    """The library tracks that each artist is credited on, under its lead.

    A track that credits the same artist twice (a remix that credits the
    original act again) gives one row for each credit, and so does one that
    credits two artists of a group.
    """
    # Few artists have a lead, so the join is with them only.
    member = (
        select(DBArtist.id, DBArtist.lead_id)
        .where(DBArtist.lead_id.is_not(None), DBArtist.user_id == user_id)
        .subquery()
    )
    return (
        select(
            func.coalesce(member.c.lead_id, DBTrackArtist.artist_id).label("owner_id"),
            DBTrack.id.label("track_id"),
            DBTrack.play_count,
        )
        .join(DBTrack, DBTrack.id == DBTrackArtist.track_id)
        .outerjoin(member, member.c.id == DBTrackArtist.artist_id)
        .where(
            DBTrackArtist.user_id == user_id,
            DBTrack.user_id == user_id,
            in_library(user_id, few=few),
        )
    )


def _is_favorite(user_id: str) -> ColumnElement[bool]:
    """Whether the user has favorited the artist, or one that is shown with it."""
    return shown_as().in_(favorite_leads(user_id).correlate(None))


def _attach_favorited_at(
    stmt: Select[DBArtist], user_id: str
) -> tuple[Select[DBArtist], ColumnElement[object]]:
    """When the user first favorited an artist of the group; NULL when never."""
    member = aliased(DBArtist)
    favorited = (
        select(
            shown_as(member).label("lead_id"),
            func.min(DBArtistFavorite.favorited_at).label("favorited_at"),
        )
        .join(DBArtistFavorite, DBArtistFavorite.artist_id == member.id)
        .where(DBArtistFavorite.user_id == user_id)
        .group_by(shown_as(member))
        .subquery()
    )
    return (
        stmt.outerjoin(favorited, favorited.c.lead_id == DBArtist.id),
        favorited.c.favorited_at,
    )


# Every sort the domain declares ``computed`` that is not a total. The keyset
# unit suite asserts that none is missing.
COMPUTED_SORT_COLUMNS: Final[Mapping[str, AttachSortColumn[DBArtist]]] = {
    "favorited_at": _attach_favorited_at,
}


class ArtistRepository(CanonicalRepository[DBArtist, Artist]):
    """Repository for canonical artist operations."""

    favorites: ArtistFavoriteRepository

    def __init__(self, session: AsyncSession) -> None:
        """Initialize repository with session and mapper."""
        super().__init__(
            session,
            model_class=DBArtist,
            mapper=ArtistMapper(),
            mapping_columns=MappingColumns.of(
                DBArtistMapping.__table__.c, ARTIST_MAPPING_SHAPE
            ),
            library_tracks=_library_tracks,
            mbid_column="mbid",
            computed_sorts=COMPUTED_SORT_COLUMNS,
        )
        self.favorites = ArtistFavoriteRepository(session)

    @override
    def _listed(
        self, has_library_track: ColumnElement[bool], *, user_id: str
    ) -> ColumnElement[bool]:
        """A favorite is in the library also without a track there."""
        return or_(has_library_track, _is_favorite(user_id))

    @override
    def _in_library(self, user_id: str) -> ColumnElement[bool]:
        """Whether the artist's group is in the library.

        The leads that have a library track are one list, which the database
        reads once for a statement. One lookup for each artist takes about ten
        times as long to count the library.
        """
        tracks = _library_tracks(user_id).subquery()
        owners = select(tracks.c.owner_id).where(tracks.c.owner_id.is_not(None))
        return self._listed(shown_as().in_(owners), user_id=user_id)

    @override
    def _browsed(self) -> list[ColumnElement[bool]]:
        """A listing shows the lead of a group."""
        return [DBArtist.lead_id.is_(None)]

    @override
    def _owned_by(
        self,
        owner_id: ColumnElement[UUID | None],
        among: Sequence[UUID] | Select[UUID],
        *,
        user_id: str,
    ) -> ColumnElement[bool]:
        """A lead has the tracks that credit any artist of its group.

        This names the credits, which have an index. ``owner_id`` is computed.
        """
        del owner_id
        return DBTrackArtist.artist_id.in_(shown_with(among, user_id=user_id))

    @override
    def _asked_again(self) -> ColumnElement[bool]:
        """Also when it is shown with another artist: the proof of that can go."""
        return or_(super()._asked_again(), DBArtist.lead_id.is_not(None))

    @override
    def _services_of(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Select[UUID, str]:
        """A lead is on every service that an artist of its group is on."""
        return (
            select(shown_as(), DBArtistMapping.connector_name)
            .join(DBArtist, DBArtist.id == DBArtistMapping.artist_id)
            .where(
                DBArtistMapping.artist_id.in_(shown_with(entity_ids, user_id=user_id)),
                DBArtistMapping.user_id == user_id,
            )
        )

    # ── reads ────────────────────────────────────────────────────────

    @db_operation("get_artist_by_id")
    async def get_artist_by_id(self, artist_id: UUID, *, user_id: str) -> Artist | None:
        """Get the artist that this one is shown with: its lead, or itself."""
        asked = aliased(DBArtist)
        row = await self._execute_query_one(
            select(DBArtist).where(
                DBArtist.id
                == select(shown_as(asked))
                .where(asked.id == artist_id, asked.user_id == user_id)
                .scalar_subquery(),
                DBArtist.user_id == user_id,
            )
        )
        return None if row is None else await self.mapper.to_domain(row)

    @db_operation("get_artist_profiles")
    async def get_profiles(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> dict[UUID, ArtistProfile]:
        """The profile of each artist of a batch, summed in one grouped query."""
        if not artist_ids:
            return {}
        # An artist has its own credits, and a lead also those of its group.
        credited = union_all(
            select(DBArtist.id.label("owner_id"), DBArtist.id.label("artist_id")).where(
                DBArtist.id.in_(artist_ids), DBArtist.user_id == user_id
            ),
            select(DBArtist.lead_id, DBArtist.id).where(
                DBArtist.lead_id.in_(artist_ids), DBArtist.user_id == user_id
            ),
        ).subquery()
        owner = aliased(DBArtist)
        songs = (
            select(
                credited.c.owner_id,
                owner.name_key,
                DBTrack.id,
                DBTrack.title,
                DBTrack.play_count,
            )
            .join(owner, owner.id == credited.c.owner_id)
            .join(DBTrackArtist, DBTrackArtist.artist_id == credited.c.artist_id)
            .join(DBTrack, DBTrack.id == DBTrackArtist.track_id)
            .where(
                DBTrackArtist.user_id == user_id,
                DBTrack.user_id == user_id,
                in_library(user_id, few=True),
            )
            .distinct()
            .subquery()
        )
        named_alike = func.count().over(partition_by=(songs.c.id, songs.c.name_key))
        told = select(songs, (named_alike > 1).label("credits_both")).subquery()
        most_telling_first = aggregate_order_by(
            told.c.title, told.c.credits_both, told.c.play_count.desc(), told.c.title
        )
        totals = (
            select(
                told.c.owner_id,
                func.count().label("track_count"),
                func.sum(told.c.play_count).label("play_count"),
                func.array_agg(most_telling_first)[1].label("example_title"),
            )
            .group_by(told.c.owner_id)
            .subquery()
        )
        rows = await self.session.execute(
            select(
                DBArtist,
                func.jsonb_extract_path_text(
                    DBConnectorArtist.raw_metadata, "disambiguation", type_=String()
                ),
                cast("ColumnElement[int]", func.coalesce(totals.c.track_count, 0)),
                cast("ColumnElement[int]", func.coalesce(totals.c.play_count, 0)),
                cast("ColumnElement[str | None]", totals.c.example_title),
            )
            .outerjoin(totals, totals.c.owner_id == DBArtist.id)
            .outerjoin(
                DBConnectorArtist,
                and_(
                    DBConnectorArtist.connector_name == MUSICBRAINZ_CONNECTOR,
                    DBConnectorArtist.connector_artist_identifier == DBArtist.page_mbid,
                ),
            )
            .where(DBArtist.id.in_(artist_ids), DBArtist.user_id == user_id)
            # A write through Core can have changed a row since it was read.
            .execution_options(populate_existing=True)
        )
        return {
            row.id: ArtistProfile(
                artist=await self.mapper.to_domain(row),
                disambiguation=disambiguation,
                track_count=track_count,
                play_count=play_count,
                example_title=example_title,
            )
            for row, disambiguation, track_count, play_count, example_title in rows
        }

    @db_operation("find_namesakes")
    async def find_namesakes(
        self, artist_ids: Collection[UUID] | None = None, *, user_id: str
    ) -> dict[UUID, frozenset[UUID]]:
        """The other artists that have the name of each one."""
        leads = (DBArtist.user_id == user_id, DBArtist.lead_id.is_(None))
        shared = (
            select(DBArtist.name_key)
            .where(*leads)
            .group_by(DBArtist.name_key)
            .having(func.count() > 1)
        )
        if artist_ids is not None:
            asked = select(DBArtist.name_key).where(
                DBArtist.id.in_(artist_ids), DBArtist.user_id == user_id
            )
            shared = shared.where(DBArtist.name_key.in_(asked))
        rows = await self.session.execute(
            select(DBArtist.name_key, DBArtist.id).where(
                *leads, DBArtist.name_key.in_(shared)
            )
        )
        named: dict[str | None, set[UUID]] = {}
        for name_key, artist_id in rows:
            named.setdefault(name_key, set()).add(artist_id)
        wanted = None if artist_ids is None else set(artist_ids)
        return {
            artist_id: frozenset(ids - {artist_id})
            for ids in named.values()
            for artist_id in (ids if wanted is None else ids & wanted)
        }

    # ── listing ──────────────────────────────────────────────────────

    @db_operation("list_artists")
    async def list_artists(
        self,
        *,
        user_id: str,
        query: str | None = None,
        favorites_only: bool = False,
        among: Collection[UUID] | None = None,
        sort_by: ArtistSortBy = DEFAULT_ARTIST_SORT,
        limit: int = 50,
        offset: int = 0,
        after_value: SortKey | None = None,
        after_id: UUID | None = None,
        include_total: bool = True,
    ) -> ArtistListingPage:
        """List artists with search, favorites filter, sorting and pagination."""
        page = await self._fetch_listing(
            self._build_list_filters(
                user_id=user_id,
                query=query,
                favorites_only=favorites_only,
                among=among,
            ),
            user_id=user_id,
            sort=ARTIST_SORTS[sort_by],
            limit=limit,
            offset=offset,
            after_value=after_value,
            after_id=after_id,
            include_total=include_total,
        )
        artist_ids = [artist.id for artist in page.entities]
        return ArtistListingPage(
            artists=page.entities,
            total=page.total,
            track_counts=page.totals.track_counts,
            play_counts=page.totals.play_counts,
            favorited_ids=await self.favorites.get_favorite_status_batch(
                artist_ids, user_id=user_id
            ),
            connector_names=await self._connector_names(artist_ids, user_id=user_id),
            next_page_key=page.next_page_key,
        )

    def _build_list_filters(
        self,
        *,
        user_id: str,
        query: str | None,
        favorites_only: bool,
        among: Collection[UUID] | None,
    ) -> list[ColumnElement[bool]]:
        """WHERE conditions for :meth:`list_artists`, tenant scope aside."""
        conditions: list[ColumnElement[bool]] = []
        if query:
            # Any name in the group finds it. pg_trgm GIN accelerates the
            # substring ILIKE (migration 060).
            named = aliased(DBArtist)
            conditions.append(
                DBArtist.id.in_(
                    select(shown_as(named)).where(
                        named.user_id == user_id, named.name.ilike(f"%{query}%")
                    )
                )
            )
        if favorites_only:
            conditions.append(_is_favorite(user_id))
        if among is not None:
            conditions.append(DBArtist.id.in_(among))
        return conditions

    # ── writes ───────────────────────────────────────────────────────

    @db_operation("save_artists")
    async def save_artists(self, artists: Sequence[Artist]) -> list[Artist]:
        """Insert a batch of new canonical artists in one statement."""
        if not artists:
            return []

        result = await insert_rows(
            self.session,
            pg_insert(DBArtist).returning(DBArtist),
            self._new_rows(artists),
        )
        # RETURNING does not promise the input order.
        saved = {row.id: row for row in result.scalars().all()}
        return [await self.mapper.to_domain(saved[artist.id]) for artist in artists]

    @db_operation("set_identity")
    async def set_identity(
        self, identities: Sequence[ArtistIdentity], *, user_id: str
    ) -> None:
        """Write the MusicBrainz anchor and kind of a batch, touching ``updated_at``.

        One ``UPDATE … FROM (VALUES …)``.
        """
        if not identities:
            return
        identity_values = sa_values(
            sa_column("artist_id", PGUUID(as_uuid=True)),
            sa_column("mbid", String()),
            sa_column("kind", String()),
            name="identity_values",
        ).data([(i.artist_id, i.mbid, i.kind) for i in identities])
        await self.session.execute(
            update(DBArtist)
            .where(
                DBArtist.id == identity_values.c.artist_id,
                DBArtist.user_id == user_id,
            )
            .values(
                mbid=identity_values.c.mbid,
                kind=identity_values.c.kind,
                updated_at=datetime.now(UTC),
            )
        )

    @db_operation("set_page_mbids")
    async def set_page_mbids(
        self, pages: Mapping[UUID, str | None], *, user_id: str
    ) -> None:
        """Write the MusicBrainz artist that each artist's Spotify pages lead to."""
        if not pages:
            return
        led_to = batch_table(
            "led_to",
            [sa_column("artist_id", PGUUID()), sa_column("page_mbid", String())],
            list(pages.items()),
        )
        await self.session.execute(
            update(DBArtist)
            .where(DBArtist.id == led_to.c.artist_id, DBArtist.user_id == user_id)
            .values(page_mbid=led_to.c.page_mbid)
        )
