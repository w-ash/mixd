"""Schemas for user settings endpoints."""

from typing import Literal

from pydantic import BaseModel, Field

# The lowest rating that mixd sends to a service as a like.
type LikesFrom = Literal["yah", "star"]


class UserSettingsResponse(BaseModel):
    """Full user settings object."""

    theme_mode: str
    # One entry for each service that mixd can send likes to, by its registry name.
    likes_from: dict[str, LikesFrom] = Field(default_factory=dict)


class UserSettingsPatch(BaseModel):
    """Partial settings update — only include fields to change."""

    theme_mode: str | None = None
    # Only the services to change. The others keep their setting.
    likes_from: dict[str, LikesFrom] | None = None
