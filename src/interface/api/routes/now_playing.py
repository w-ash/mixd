"""What the user's streaming service plays: read it, steer it, mark the song."""

from fastapi import APIRouter, Depends

from src.application.use_cases.now_playing import (
    run_get_now_playing,
    run_steer_playback,
)
from src.application.use_cases.playing_track import (
    run_find_playing_track,
    run_mark_playing_song,
)
from src.domain.entities.playback import PlaybackAction
from src.interface.api.deps import get_current_user_id
from src.interface.api.schemas.now_playing import (
    MarkPlayingSongRequest,
    NowPlayingSchema,
    PlayingTrackLookupSchema,
    PlayingTrackSchema,
    SteerRequest,
    SteerResultSchema,
    to_now_playing,
    to_playing_track,
)

router = APIRouter(prefix="/now-playing", tags=["now-playing"])


@router.get("")
async def get_now_playing(
    user_id: str = Depends(get_current_user_id),
) -> NowPlayingSchema:
    """What plays right now. Every state is a 200, also a sign-in that is missing."""
    return to_now_playing(await run_get_now_playing(user_id))


@router.get("/track")
async def get_playing_track(
    service: str,
    song_id: str,
    user_id: str = Depends(get_current_user_id),
) -> PlayingTrackLookupSchema:
    """The library's track for a song that plays. Stores nothing."""
    playing = await run_find_playing_track(user_id, service, song_id)
    return PlayingTrackLookupSchema(
        track=to_playing_track(playing) if playing else None
    )


@router.post("/track")
async def mark_playing_song(
    body: MarkPlayingSongRequest,
    user_id: str = Depends(get_current_user_id),
) -> PlayingTrackSchema:
    """Tag or rate a song that plays, and bring it into the library if it is new."""
    playing = await run_mark_playing_song(
        user_id,
        body.service,
        body.song_id,
        raw_tag=body.tag,
        preference=body.preference,
    )
    return to_playing_track(playing)


@router.post("/{action}")
async def steer_playback(
    action: PlaybackAction,
    body: SteerRequest | None = None,
    user_id: str = Depends(get_current_user_id),
) -> SteerResultSchema:
    """Pause, resume, skip or seek on the user's device. Sent once, never repeated."""
    result = await run_steer_playback(
        user_id, action, body.position_ms if body else None
    )
    return SteerResultSchema(
        outcome=result.outcome,
        message=result.message,
        retry_after_seconds=result.retry_after_seconds,
    )
