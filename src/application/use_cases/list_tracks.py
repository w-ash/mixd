"""Use case for listing and searching tracks, by default the library's.

Merged search+list: when `query` is provided it's a search, when None it's a
plain listing. This avoids two nearly-identical use cases and maps cleanly to
`GET /tracks?q=...`.
"""

from collections.abc import Callable, Sequence
from typing import Final, Literal
from uuid import UUID

from attrs import define, field

from src.application.pagination import next_page_cursor, resolve_cursor
from src.application.use_cases._shared.track_annotations import read_track_annotations
from src.config.constants import BusinessLimits
from src.domain.entities import Track
from src.domain.entities.preference import PreferenceState
from src.domain.entities.tag import normalize_tag
from src.domain.repositories.keyset import sort_or_default
from src.domain.repositories.track import (
    DEFAULT_LIBRARY_SCOPE,
    DEFAULT_TRACK_SORT,
    NO_PLAY_FILTERS,
    TRACK_SORTS,
    LibraryScope,
    PlayFilters,
    TrackFacets,
    TrackListingPage,
    TrackSortBy,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

_known_sort: Final[Callable[[str], TrackSortBy]] = sort_or_default(
    TRACK_SORTS, DEFAULT_TRACK_SORT
)


def _normalize_tags(tags: Sequence[str] | None) -> tuple[str, ...] | None:
    """Canonicalize filter tags so every caller matches stored (normalized) tags.

    Normalization lives on the Command — not the web handler — so the CLI and
    any future caller get the same behavior the web applied at its boundary
    (``?tag=Mood:Chill`` → ``mood:chill``). Invalid tags raise ``ValueError``.
    """
    if tags is None:
        return None
    return tuple(normalize_tag(t) for t in tags)


@define(frozen=True, slots=True)
class ListTracksCommand:
    """Parameters for listing/searching tracks."""

    user_id: str
    query: str | None = None
    liked: bool | None = None
    connector: str | None = None
    preference: str | None = None
    tags: Sequence[str] | None = field(default=None, converter=_normalize_tags)
    tag_mode: Literal["and", "or"] = "and"
    namespace: str | None = None
    # Every track carrying a credit resolved to this canonical artist — the
    # artist detail page's track table, and ``GET /tracks?artist_id=``.
    artist_id: UUID | None = None
    # Every track on this canonical album.
    album_id: UUID | None = None
    play_filters: PlayFilters = NO_PLAY_FILTERS
    library: LibraryScope = DEFAULT_LIBRARY_SCOPE
    sort_by: TrackSortBy = field(default=DEFAULT_TRACK_SORT, converter=_known_sort)
    limit: int = field(default=BusinessLimits.DEFAULT_PAGE_SIZE)
    offset: int = 0
    cursor: str | None = None
    include_facets: bool = False


@define(frozen=True, slots=True)
class ListTracksResult:
    """Paginated track listing result."""

    tracks: list[Track]
    total: int | None
    limit: int
    offset: int
    liked_track_ids: set[UUID]
    # The listed tracks that are not in the library.
    outside_library_ids: set[UUID]
    preference_map: dict[UUID, PreferenceState]
    tag_map: dict[UUID, list[str]] = field(factory=dict)
    next_cursor: str | None = None
    facets: TrackFacets | None = None


@define(slots=True)
class ListTracksUseCase:
    """List and search tracks with server-side pagination, filtering, and sorting."""

    async def execute(
        self, command: ListTracksCommand, uow: UnitOfWorkProtocol
    ) -> ListTracksResult:
        """Execute the track listing operation.

        Resolves an optional cursor to its keyset bounds, reads the page, and
        encodes the next-page cursor for the response.
        """
        sort = TRACK_SORTS[command.sort_by]
        after_value, after_id = resolve_cursor(command.cursor, sort)

        async with uow:
            track_repo = uow.get_track_repository()
            page: TrackListingPage = await track_repo.list_tracks(
                user_id=command.user_id,
                query=command.query,
                liked=command.liked,
                connector=command.connector,
                preference=command.preference,
                tags=command.tags,
                tag_mode=command.tag_mode,
                namespace=command.namespace,
                artist_id=command.artist_id,
                album_id=command.album_id,
                play_filters=command.play_filters,
                library=command.library,
                sort_by=command.sort_by,
                limit=command.limit,
                offset=command.offset,
                after_value=after_value,
                after_id=after_id,
                include_total=after_id is None,
                include_facets=command.include_facets,
            )

            annotations = await read_track_annotations(
                [t.id for t in page["tracks"]], uow, user_id=command.user_id
            )

            return ListTracksResult(
                tracks=page["tracks"],
                total=page["total"],
                limit=command.limit,
                offset=command.offset,
                liked_track_ids=page["liked_track_ids"],
                outside_library_ids=page["outside_library_ids"],
                preference_map=annotations.preferences,
                tag_map=annotations.tags,
                next_cursor=next_page_cursor(sort, page["next_page_key"]),
                facets=page["facets"],
            )
