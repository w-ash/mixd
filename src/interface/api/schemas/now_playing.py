"""Pydantic schemas for the now-playing endpoints."""

from typing import Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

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


class MarkPlayingSongRequest(BaseModel):
    """The first mark on a song: one tag, or one rating."""

    service: str
    song_id: str
    tag: TagString | None = None
    preference: PreferenceState | None = None

    @model_validator(mode="after")
    def one_mark(self) -> Self:
        """Refuse a request with no mark, or with two."""
        if (self.tag is None) == (self.preference is None):
            raise ValueError("Give either a tag or a preference")
        return self
