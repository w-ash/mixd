"""Album enrichment endpoint.

A long operation: it returns an ``operation_id`` to subscribe to over SSE.
"""

from fastapi import APIRouter, Depends

from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.albums import EnrichAlbumsRequest
from src.interface.api.schemas.imports import OperationStartedResponse
from src.interface.api.services.album_enrichment import launch_album_enrichment

router = APIRouter(prefix="/albums", tags=["albums"])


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
