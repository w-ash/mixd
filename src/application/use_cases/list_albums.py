"""Use case for listing and searching albums in the library.

One use case serves the search and the plain listing, as ``list_artists.py``
does. The side maps (totals, service names, covers) come from the
repository in one query each for the whole page.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from attrs import define, field

from src.application.pagination import next_page_cursor, resolve_cursor
from src.config.constants import BusinessLimits
from src.domain.entities.album import Album
from src.domain.repositories.album import (
    ALBUM_SORTS,
    DEFAULT_ALBUM_SORT,
    AlbumSortBy,
)
from src.domain.repositories.keyset import sort_or_default
from src.domain.repositories.uow import UnitOfWorkProtocol

_known_sort: Final[Callable[[str], AlbumSortBy]] = sort_or_default(
    ALBUM_SORTS, DEFAULT_ALBUM_SORT
)


@define(frozen=True, slots=True)
class ListAlbumsCommand:
    """Parameters for listing/searching albums.

    ``search`` matches the title and each credited artist name. ``artist_id``
    keeps the albums credited to that canonical artist.
    """

    user_id: str
    cursor: str | None = None
    limit: int = field(default=BusinessLimits.DEFAULT_PAGE_SIZE)
    offset: int = 0
    search: str | None = None
    sort_by: AlbumSortBy = field(default=DEFAULT_ALBUM_SORT, converter=_known_sort)
    artist_id: UUID | None = None


@define(frozen=True, slots=True)
class ListAlbumsResult:
    """Paginated album listing result plus the per-row side maps.

    ``total`` is None on a cursor page. An album with no cover has no key in
    ``cover_urls``.
    """

    albums: list[Album]
    total: int | None
    limit: int
    offset: int
    next_cursor: str | None = None
    track_counts: dict[UUID, int] = field(factory=dict)
    play_counts: dict[UUID, int] = field(factory=dict)
    connector_names: dict[UUID, list[str]] = field(factory=dict)
    cover_urls: dict[UUID, str] = field(factory=dict)


@define(slots=True)
class ListAlbumsUseCase:
    """List and search albums with server-side pagination, filtering, sorting."""

    async def execute(
        self, command: ListAlbumsCommand, uow: UnitOfWorkProtocol
    ) -> ListAlbumsResult:
        """Execute the album listing operation."""
        sort = ALBUM_SORTS[command.sort_by]
        after_value, after_id = resolve_cursor(command.cursor, sort)

        async with uow:
            page = await uow.get_album_repository().list_albums(
                user_id=command.user_id,
                query=command.search,
                artist_id=command.artist_id,
                sort_by=command.sort_by,
                limit=command.limit,
                offset=command.offset,
                after_value=after_value,
                after_id=after_id,
                include_total=after_id is None,
            )

            return ListAlbumsResult(
                albums=page["albums"],
                total=page["total"],
                limit=command.limit,
                offset=command.offset,
                next_cursor=next_page_cursor(sort, page["next_page_key"]),
                track_counts=page["track_counts"],
                play_counts=page["play_counts"],
                connector_names=page["connector_names"],
                cover_urls=page["cover_urls"],
            )


async def run_list_albums(
    *,
    user_id: str,
    search: str | None = None,
    artist_id: UUID | None = None,
    sort_by: AlbumSortBy = DEFAULT_ALBUM_SORT,
    limit: int = 50,
) -> ListAlbumsResult:
    """List albums via ``execute_use_case`` — the CLI's entry point."""
    from src.application.runner import execute_use_case

    command = ListAlbumsCommand(
        user_id=user_id,
        search=search,
        artist_id=artist_id,
        sort_by=sort_by,
        limit=limit,
    )
    return await execute_use_case(
        lambda uow: ListAlbumsUseCase().execute(command, uow), user_id=user_id
    )
