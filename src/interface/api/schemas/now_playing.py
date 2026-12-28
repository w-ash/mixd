"""Pydantic schemas for the now-playing endpoints."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.application.use_cases.now_playing import GetNowPlayingResult
from src.application.use_cases.playing_track import (
    MarkPlayingSongResult,
    PlayingTrack,
)
from src.domain.entities.playback import (
    PlaybackAction,
    PlaybackState,
    PlayingKind,
    SteerOutcome,
)
from src.domain.entities.preference import PreferenceState
from src.interface.api.schemas.tracks import TagString


class PlayingItemSchema(BaseModel):
    """What plays. ``song_id`` is the service's own id, null unless it is a song."""

    model_config = ConfigDict(from_attributes=True)

    kind: PlayingKind
    title: str
    artists: list[str]
    image_url: str | None
    duration_ms: int | None
    url: str | None
    song_id: str | None


class NowPlayingSchema(BaseModel):
    """What the user's streaming service plays, or why mixd can't say.

    ``item`` is set for ``playing`` and ``paused`` only. ``blocked_actions`` are
    those that the service refuses for this item. ``message`` says in plain words
    what is wrong, for every state that the user should read about. After
    ``retry_after_seconds`` it is worth asking again; before that it isn't.
    """

    state: PlaybackState
    service: str
    service_label: str
    item: PlayingItemSchema | None
    progress_ms: int | None
    blocked_actions: list[PlaybackAction]
    message: str | None
    retry_after_seconds: int | None


class SteerRequest(BaseModel):
    """``position_ms`` is for ``seek`` only."""

    position_ms: int | None = Field(default=None, ge=0)


class SteerResultSchema(BaseModel):
    """How the action ended. ``message`` is null when it is ``done``."""

    model_config = ConfigDict(from_attributes=True)

    outcome: SteerOutcome
    message: str | None
    retry_after_seconds: int | None


class PlayingTrackSchema(BaseModel):
    """The library's own track for a song that plays, with the user's marks."""

    id: UUID
    title: str
    preference: PreferenceState | None
    tags: list[str]


class PlayingTrackLookupSchema(BaseModel):
    """``track`` is null when the library doesn't have the song."""

    track: PlayingTrackSchema | None


class SongMarksSchema(BaseModel):
    """What the user has put on a song."""

    preference: PreferenceState | None
    tags: list[str]


class MarkedSongSchema(BaseModel):
    """The track after a mark, and what an Undo has to restore."""

    track: PlayingTrackSchema
    before: SongMarksSchema


class MarkPlayingSongRequest(BaseModel):
    """The first mark on a song: one tag, or one rating."""

    service: str
    song_id: str
    tag: TagString | None = None
    preference: PreferenceState | None = None


def to_now_playing(result: GetNowPlayingResult) -> NowPlayingSchema:
    """The answer of one read, for the web."""
    playback = result.playback
    return NowPlayingSchema(
        state=result.state,
        service=result.service.name,
        service_label=result.service.display_name,
        item=PlayingItemSchema.model_validate(playback.item) if playback else None,
        progress_ms=playback.progress_ms if playback else None,
        blocked_actions=sorted(playback.blocked_actions) if playback else [],
        message=result.message,
        retry_after_seconds=result.retry_after_seconds,
    )


def to_playing_track(playing: PlayingTrack) -> PlayingTrackSchema:
    """A song's track and the user's marks on it, for the web."""
    return PlayingTrackSchema(
        id=playing.track.id,
        title=playing.track.title,
        preference=playing.preference,
        tags=list(playing.tags),
    )


def to_marked_song(result: MarkPlayingSongResult) -> MarkedSongSchema:
    """A song that was just marked, for the web."""
    return MarkedSongSchema(
        track=to_playing_track(result.playing),
        before=SongMarksSchema(
            preference=result.before.preference, tags=list(result.before.tags)
        ),
    )
