"""Schemas for user settings endpoints."""

from typing import Literal

from pydantic import BaseModel, Field

# What a like means on a service. A new like there gives a song at least this rating,
# and mixd likes the songs there that have it or a better one.
type LikeMeans = Literal["yah", "star"]


class UserSettingsResponse(BaseModel):
    """Full user settings object."""

    theme_mode: str
    # One entry for each service that mixd reads likes from or sends them to, by its
    # registry name.
    like_means: dict[str, LikeMeans] = Field(default_factory=dict)


class UserSettingsPatch(BaseModel):
    """Partial settings update — only include fields to change."""

    theme_mode: str | None = None
    # Only the services to change. The others keep their setting.
    like_means: dict[str, LikeMeans] | None = None
