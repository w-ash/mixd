"""Album browse, detail and enrichment endpoints.

``GET /albums`` is the merged list+search the albums page loads. Enrichment is
a long operation: it returns an ``operation_id`` to subscribe to over SSE.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.application.runner import execute_use_case
from src.application.use_cases.get_album_detail import (
    GetAlbumDetailCommand,
    GetAlbumDetailUseCase,
)
from src.application.use_cases.list_albums import (
    ListAlbumsCommand,
    ListAlbumsUseCase,
)
from src.domain.repositories.album import DEFAULT_ALBUM_SORT, AlbumSortBy
from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.albums import (
    AlbumDetailSchema,
    EnrichAlbumsRequest,
    PaginatedAlbumsResponse,
    to_album_detail,
    to_album_summary,
)
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.services.album_enrichment import launch_album_enrichment

router = APIRouter(prefix="/albums", tags=["albums"])


@router.get("")
async def list_albums(
    user_id: str = Depends(get_current_user_id),
    search: str | None = Query(
        default=None, description="Substring match on title or credited artist"
    ),
    artist_id: Annotated[
        UUID | None,
        Query(description="Only albums credited to this canonical artist."),
    ] = None,
    sort: Annotated[
        AlbumSortBy, Query(description="Sort field and direction")
    ] = DEFAULT_ALBUM_SORT,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(
        default=None, description="Opaque cursor for keyset pagination"
    ),
) -> PaginatedAlbumsResponse:
    """List albums with optional search, artist filter, sorting, paging."""
    command = ListAlbumsCommand(
        user_id=user_id,
        search=search,
        artist_id=artist_id,
        sort_by=sort,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )
    result = await execute_use_case(
        lambda uow: ListAlbumsUseCase().execute(command, uow), user_id=user_id
    )
    return PaginatedAlbumsResponse(
        data=[to_album_summary(album, result) for album in result.albums],
        total=result.total,
        limit=result.limit,
        offset=result.offset,
        next_cursor=result.next_cursor,
    )


@router.post("/enrich")
async def enrich_albums(
    body: EnrichAlbumsRequest,
    user_id: str = Depends(get_current_user_id),
) -> OperationStartedResponse:
    """Identify albums on MusicBrainz and complete them from Spotify, in the background."""
    return await launch_album_enrichment(
        user_id=user_id,
        limit=body.limit,
        refresh_older_than_days=body.refresh_older_than_days,
    )


@router.get("/{album_id}")
async def get_album_detail(
    album_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> AlbumDetailSchema:
    """Get one album with its ordered tracks and its service editions."""
    command = GetAlbumDetailCommand(user_id=user_id, album_id=album_id)
    result = await execute_use_case(
        lambda uow: GetAlbumDetailUseCase().execute(command, uow), user_id=user_id
    )
    return to_album_detail(result)
