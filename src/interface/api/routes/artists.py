"""Artist browse, detail, favorite and minting endpoints.

``GET /artists`` is the merged list+search the artists page loads; the favorite
pair mirrors the track preference pair (POST reports whether anything changed,
DELETE is idempotent and answers 204 either way). The answer pair stores what the
user says about two artists, and with it which are shown as one, and undoes it.
The list and the detail start the lookup of what their artists lack, and do not
wait for it. Minting reads
canonical artists out of the credits already stored: a long operation, which
returns an ``operation_id`` to subscribe to over SSE.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from src.application.runner import execute_use_case
from src.application.use_cases.answer_same_artist import (
    AnswerSameArtistCommand,
    AnswerSameArtistUseCase,
    UndoSameArtistAnswerCommand,
    UndoSameArtistAnswerUseCase,
)
from src.application.use_cases.favorite_artist import (
    FavoriteArtistCommand,
    FavoriteArtistUseCase,
)
from src.application.use_cases.get_artist_detail import (
    GetArtistDetailCommand,
    GetArtistDetailUseCase,
)
from src.application.use_cases.list_artists import (
    ListArtistsCommand,
    ListArtistsUseCase,
)
from src.domain.repositories.artist import DEFAULT_ARTIST_SORT, ArtistSortBy
from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.artists import (
    ArtistDetailSchema,
    FavoriteArtistResponse,
    MintArtistsRequest,
    PaginatedArtistsResponse,
    ReplacedAnswersSchema,
    SameArtistRequest,
    to_artist_detail,
    to_artist_summary,
    to_replaced_answers,
)
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.services.artist_minting import launch_artist_minting
from src.interface.api.services.detail_fetch import fetch_artist_details

router = APIRouter(prefix="/artists", tags=["artists"])


@router.get("")
async def list_artists(
    user_id: str = Depends(get_current_user_id),
    search: str | None = Query(default=None, description="Substring match on name"),
    favorites_only: bool = Query(
        default=False, description="Only artists the user favorited"
    ),
    same_name: bool = Query(
        default=False,
        description=(
            "Only artists that can be the same act as another one with their name, "
            "while nobody said if they are"
        ),
    ),
    sort: Annotated[
        ArtistSortBy, Query(description="Sort field and direction")
    ] = DEFAULT_ARTIST_SORT,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(
        default=None, description="Opaque cursor for keyset pagination"
    ),
) -> PaginatedArtistsResponse:
    """List artists with optional search, favorites filter, sorting, paging."""
    command = ListArtistsCommand(
        user_id=user_id,
        search=search,
        favorites_only=favorites_only,
        same_name=same_name,
        sort_by=sort,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )
    result = await execute_use_case(
        lambda uow: ListArtistsUseCase().execute(command, uow), user_id=user_id
    )
    return PaginatedArtistsResponse(
        data=[to_artist_summary(a, result) for a in result.artists],
        total=result.total,
        limit=result.limit,
        offset=result.offset,
        next_cursor=result.next_cursor,
        details_pending=fetch_artist_details(result.artists, user_id=user_id),
    )


@router.post("/mint")
async def mint_artists(
    body: MintArtistsRequest,
    user_id: str = Depends(get_current_user_id),
) -> OperationStartedResponse:
    """Mint canonical artists from the library's stored connector credits."""
    return await launch_artist_minting(
        user_id=user_id, limit=body.limit, dry_run=body.dry_run
    )


@router.get("/{artist_id}")
async def get_artist_detail(
    artist_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> ArtistDetailSchema:
    """Get one artist with connector mappings, track and play counts and favorite state.

    An artist that is shown as part of another one gives that one, so ``id`` can
    be another id than the one in the address.
    """
    command = GetArtistDetailCommand(user_id=user_id, artist_id=artist_id)
    result = await execute_use_case(
        lambda uow: GetArtistDetailUseCase().execute(command, uow), user_id=user_id
    )
    beside = (compared.profile for compared in [*result.includes, *result.others])
    return to_artist_detail(
        result,
        details_pending=fetch_artist_details(
            [profile.artist for profile in (result.profile, *beside)], user_id=user_id
        ),
    )


@router.put("/{artist_id}/answers/{other_id}")
async def answer_same_artist(
    artist_id: UUID,
    other_id: UUID,
    body: SameArtistRequest,
    user_id: str = Depends(get_current_user_id),
) -> ReplacedAnswersSchema:
    """Say that two artists are the same act, or that they are two.

    "Two" about an artist that is shown as part of the first one takes it out.
    Send the response to ``PUT /artists/answers`` to undo it.
    """
    command = AnswerSameArtistCommand(
        user_id=user_id, artist_id=artist_id, other_id=other_id, same=body.same
    )
    result = await execute_use_case(
        lambda uow: AnswerSameArtistUseCase().execute(command, uow), user_id=user_id
    )
    return to_replaced_answers(result.replaced)


@router.put("/answers", status_code=204)
async def undo_same_artist_answer(
    body: ReplacedAnswersSchema,
    user_id: str = Depends(get_current_user_id),
) -> Response:
    """Undo an answer about two artists: put back what it replaced."""
    command = UndoSameArtistAnswerCommand(user_id=user_id, replaced=body.to_changes())
    _ = await execute_use_case(
        lambda uow: UndoSameArtistAnswerUseCase().execute(command, uow),
        user_id=user_id,
    )
    return Response(status_code=204)


@router.post("/{artist_id}/favorite")
async def favorite_artist(
    artist_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> FavoriteArtistResponse:
    """Favorite an artist. Repeat calls succeed with ``changed=false``."""
    command = FavoriteArtistCommand(
        user_id=user_id, artist_id=artist_id, is_favorited=True
    )
    result = await execute_use_case(
        lambda uow: FavoriteArtistUseCase().execute(command, uow), user_id=user_id
    )
    return FavoriteArtistResponse.model_validate(result)


@router.delete("/{artist_id}/favorite", status_code=204)
async def unfavorite_artist(
    artist_id: UUID,
    user_id: str = Depends(get_current_user_id),
) -> Response:
    """Unfavorite an artist. Idempotent — 204 even if it was not favorited."""
    command = FavoriteArtistCommand(
        user_id=user_id, artist_id=artist_id, is_favorited=False
    )
    await execute_use_case(
        lambda uow: FavoriteArtistUseCase().execute(command, uow), user_id=user_id
    )
    return Response(status_code=204)
