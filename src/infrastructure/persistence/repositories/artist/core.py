"""Canonical artist persistence: save, look up, list, enrich.

The listing, its paging and its totals are the shared
:class:`CanonicalRepository`, over the tracks that credit each artist. The
favorite timestamp that one sort orders by is a correlated subquery on
``artist_favorites``.
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final, cast, override
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Select,
    String,
    column as sa_column,
    or_,
    select,
    update,
    values as sa_values,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID, insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.domain.entities.artist import Artist
from src.domain.entities.shared import SortKey
from src.domain.repositories.artist import (
    ARTIST_SORTS,
    DEFAULT_ARTIST_SORT,
    ArtistIdentity,
    ArtistListingPage,
    ArtistSortBy,
)
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistFavorite,
    DBArtistMapping,
    DBTrack,
    DBTrackArtist,
)
from src.infrastructure.persistence.repositories._shared.canonical import (
    AttachSortColumn,
    CanonicalRepository,
)
from src.infrastructure.persistence.repositories._shared.mapping import MappingColumns
from src.infrastructure.persistence.repositories._shared.values import insert_rows
from src.infrastructure.persistence.repositories.artist.connector import (
    ARTIST_MAPPING_SHAPE,
)
from src.infrastructure.persistence.repositories.artist.favorites import (
    ArtistFavoriteRepository,
)
from src.infrastructure.persistence.repositories.artist.mapper import ArtistMapper
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.track.library import in_library

logger = get_logger(__name__)


def _library_tracks(user_id: str) -> Select[UUID | None, UUID, int]:
    """The library tracks that each artist is credited on.

    A track that credits the same artist twice (a remix that credits the
    original act again) gives one row for each credit.
    """
    return (
        select(
            DBTrackArtist.artist_id.label("owner_id"),
            DBTrack.id.label("track_id"),
            DBTrack.play_count,
        )
        .join(DBTrack, DBTrack.id == DBTrackArtist.track_id)
        .where(
            DBTrackArtist.user_id == user_id,
            DBTrack.user_id == user_id,
            in_library(user_id),
        )
    )


def _is_favorite(user_id: str) -> ColumnElement[bool]:
    """Whether the user has favorited the artist."""
    return (
        select(DBArtistFavorite.artist_id)
        .where(
            DBArtistFavorite.artist_id == DBArtist.id,
            DBArtistFavorite.user_id == user_id,
        )
        .correlate(DBArtist)
        .exists()
    )


def _favorited_at_column(user_id: str) -> ColumnElement[object]:
    """``favorited_at`` as a correlated subquery; NULL when not favorited."""
    return cast(
        "ColumnElement[object]",
        select(DBArtistFavorite.favorited_at)
        .where(
            DBArtistFavorite.artist_id == DBArtist.id,
            DBArtistFavorite.user_id == user_id,
        )
        .correlate(DBArtist)
        .scalar_subquery(),
    )


def _due_for_enrichment(older_than: datetime | None) -> ColumnElement[bool]:
    """No MBID, or last touched before ``older_than``."""
    due = DBArtist.mbid.is_(None)
    return due if older_than is None else or_(due, DBArtist.updated_at < older_than)


# Every sort the domain declares ``computed`` that is not a total. The keyset
# unit suite asserts that none is missing.
COMPUTED_SORT_COLUMNS: Final[Mapping[str, AttachSortColumn[DBArtist]]] = {
    "favorited_at": lambda stmt, user_id: (stmt, _favorited_at_column(user_id)),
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
            computed_sorts=COMPUTED_SORT_COLUMNS,
        )
        self.favorites = ArtistFavoriteRepository(session)

    @override
    def _listed(
        self, has_library_track: ColumnElement[bool], *, user_id: str
    ) -> ColumnElement[bool]:
        """A favorite is in the library also without a track there."""
        return or_(has_library_track, _is_favorite(user_id))

    # ── reads ────────────────────────────────────────────────────────

    @db_operation("get_artist_by_id")
    async def get_artist_by_id(self, artist_id: UUID, *, user_id: str) -> Artist | None:
        """Get one artist, scoped to the user."""
        return await self._find_owned(artist_id, user_id=user_id)

    @db_operation("list_needing_enrichment")
    async def list_needing_enrichment(
        self,
        *,
        user_id: str,
        older_than: datetime | None = None,
        limit: int = 100,
        excluding: Collection[UUID] = (),
    ) -> list[Artist]:
        """Library artists with no MBID, or last touched before ``older_than``."""
        return await self._least_recently_touched(
            _due_for_enrichment(older_than),
            user_id=user_id,
            limit=limit,
            excluding=excluding,
        )

    @db_operation("count_needing_enrichment")
    async def count_needing_enrichment(
        self, *, user_id: str, older_than: datetime | None = None
    ) -> int:
        """Count what :meth:`list_needing_enrichment` would list without a limit."""
        return await self._count_due(_due_for_enrichment(older_than), user_id=user_id)

    @db_operation("count_tracks_by_artist")
    async def count_tracks_by_artist(
        self, artist_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, int]:
        """Count the library tracks that credit each artist in one grouped query."""
        return (await self._totals_of(artist_ids, user_id=user_id)).track_counts

    @db_operation("count_plays_by_artist")
    async def count_plays_by_artist(
        self, artist_ids: Sequence[UUID], *, user_id: str
    ) -> dict[UUID, int]:
        """Sum the plays of each artist's credited tracks in one grouped query."""
        return (await self._totals_of(artist_ids, user_id=user_id)).play_counts

    # ── listing ──────────────────────────────────────────────────────

    @db_operation("list_artists")
    async def list_artists(
        self,
        *,
        user_id: str,
        query: str | None = None,
        favorites_only: bool = False,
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
                user_id=user_id, query=query, favorites_only=favorites_only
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
        self, *, user_id: str, query: str | None, favorites_only: bool
    ) -> list[ColumnElement[bool]]:
        """WHERE conditions for :meth:`list_artists`, tenant scope aside."""
        conditions: list[ColumnElement[bool]] = []
        if query:
            # pg_trgm GIN accelerates the substring ILIKE (migration 060).
            conditions.append(DBArtist.name.ilike(f"%{query}%"))
        if favorites_only:
            conditions.append(_is_favorite(user_id))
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
