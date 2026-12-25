"""Use case for listing and searching artists in the library.

Merged search+list, like ``list_tracks.py``: ``search`` present is a search,
absent is a plain listing, so one use case backs ``GET /artists?search=…`` and
the artists list page's unfiltered first load.

The side maps (track counts, play counts, favorited ids, connector names) come
back batched from the repository rather than being re-read per row — the list
page renders all of them on every row. So does what tells an artist from another
one in the list that has its name.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from attrs import define, field

from src.application.pagination import next_page_cursor, resolve_cursor
from src.application.use_cases._shared.artist_groups import (
    find_undecided,
    read_namesakes,
)
from src.config.constants import BusinessLimits
from src.domain.entities.artist import Artist
from src.domain.repositories.artist import (
    ARTIST_SORTS,
    DEFAULT_ARTIST_SORT,
    ArtistListingPage,
    ArtistProfile,
    ArtistSortBy,
)
from src.domain.repositories.keyset import sort_or_default
from src.domain.repositories.uow import UnitOfWorkProtocol

_known_sort: Final[Callable[[str], ArtistSortBy]] = sort_or_default(
    ARTIST_SORTS, DEFAULT_ARTIST_SORT
)


@define(frozen=True, slots=True)
class ListArtistsCommand:
    """Parameters for listing/searching artists.

    ``same_name`` keeps the artists that can be the same act as another one with
    their name, while neither the user nor MusicBrainz said if they are.
    """

    user_id: str
    cursor: str | None = None
    limit: int = field(default=BusinessLimits.DEFAULT_PAGE_SIZE)
    offset: int = 0
    search: str | None = None
    sort_by: ArtistSortBy = field(default=DEFAULT_ARTIST_SORT, converter=_known_sort)
    favorites_only: bool = False
    same_name: bool = False


@define(frozen=True, slots=True)
class ListArtistsResult:
    """Paginated artist listing result plus the per-row side maps.

    ``namesakes`` has the artists whose name another one in the list has too.
    """

    artists: list[Artist]
    total: int | None
    limit: int
    offset: int
    next_cursor: str | None = None
    track_counts: dict[UUID, int] = field(factory=dict)
    play_counts: dict[UUID, int] = field(factory=dict)
    favorited_ids: set[UUID] = field(factory=set)
    connector_names: dict[UUID, list[str]] = field(factory=dict)
    namesakes: dict[UUID, ArtistProfile] = field(factory=dict)


@define(slots=True)
class ListArtistsUseCase:
    """List and search artists with server-side pagination, filtering, sorting."""

    async def execute(
        self, command: ListArtistsCommand, uow: UnitOfWorkProtocol
    ) -> ListArtistsResult:
        """Execute the artist listing operation."""
        sort = ARTIST_SORTS[command.sort_by]
        after_value, after_id = resolve_cursor(command.cursor, sort)

        user_id = command.user_id
        async with uow:
            page: ArtistListingPage = await uow.get_artist_repository().list_artists(
                user_id=user_id,
                query=command.search,
                favorites_only=command.favorites_only,
                among=(
                    await find_undecided(uow, user_id=user_id)
                    if command.same_name
                    else None
                ),
                sort_by=command.sort_by,
                limit=command.limit,
                offset=command.offset,
                after_value=after_value,
                after_id=after_id,
                include_total=after_id is None,
            )
            namesakes = await read_namesakes(
                uow, [artist.id for artist in page["artists"]], user_id=user_id
            )

            return ListArtistsResult(
                artists=page["artists"],
                total=page["total"],
                limit=command.limit,
                offset=command.offset,
                next_cursor=next_page_cursor(sort, page["next_page_key"]),
                track_counts=page["track_counts"],
                play_counts=page["play_counts"],
                favorited_ids=page["favorited_ids"],
                connector_names=page["connector_names"],
                namesakes={i: namesakes.profiles[i] for i in namesakes.others},
            )


async def run_list_artists(
    *,
    user_id: str,
    search: str | None = None,
    favorites_only: bool = False,
    same_name: bool = False,
    sort_by: ArtistSortBy = DEFAULT_ARTIST_SORT,
    limit: int = 50,
    cursor: str | None = None,
) -> ListArtistsResult:
    """List artists via ``execute_use_case`` — the CLI's entry point."""
    from src.application.runner import execute_use_case

    command = ListArtistsCommand(
        user_id=user_id,
        search=search,
        favorites_only=favorites_only,
        same_name=same_name,
        sort_by=sort_by,
        limit=limit,
        cursor=cursor,
    )
    return await execute_use_case(
        lambda uow: ListArtistsUseCase().execute(command, uow),
        user_id=user_id,
    )
