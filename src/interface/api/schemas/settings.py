"""Schemas for user settings endpoints."""

from pydantic import BaseModel, Field

from src.domain.entities.preference import LikeMeans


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
