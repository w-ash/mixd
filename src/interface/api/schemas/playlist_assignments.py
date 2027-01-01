"""Pydantic v2 schemas for playlist rules.

A rule gives the songs that are added to a service's playlist a rating or a tag.
The domain calls it a ``PlaylistAssignment``.
"""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.domain.entities.playlist_assignment import (
    AssignmentActionType,
    ReplacedRatings,
    validate_action_value,
)
from src.interface.api.schemas.imports import OperationStartedResponse


class CreateAssignmentsRequest(BaseModel):
    """Body for POST /playlist-assignments: the same rule for several playlists.

    The playlists belong to one service. A playlist has one rating rule at most,
    so a new one takes the place of the old.
    """

    connector_playlist_ids: list[UUID] = Field(min_length=1, max_length=200)
    action_type: AssignmentActionType
    action_value: str
    # Required if the rule replaces another rating rule (the preview says so), and
    # refused with 422 if it is missing then. Ratings by hand stay in both cases.
    replaced_ratings: ReplacedRatings | None = None

    @model_validator(mode="after")
    def _normalize_action_value(self) -> Self:
        self.action_value = validate_action_value(self.action_type, self.action_value)
        return self


class AssignmentPreviewRequest(BaseModel):
    """Body for POST /playlist-assignments/preview: the rating rule to be made."""

    connector_playlist_ids: list[UUID] = Field(min_length=1, max_length=200)
    action_value: str


class ReplacedRuleSchema(BaseModel):
    """A rating rule that the new one would replace."""

    model_config = ConfigDict(from_attributes=True)

    connector_playlist_id: UUID
    playlist_name: str
    action_value: str


class AssignmentPreviewResponse(BaseModel):
    """The rules that a new rating rule replaces. Empty: there is nothing to ask."""

    model_config = ConfigDict(from_attributes=True)

    replaces: list[ReplacedRuleSchema]
    # Different songs that still have a rating from one of these rules.
    song_count: int


class AssignmentSchema(BaseModel):
    """One playlist rule, with what the list of rules shows of its playlist."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    connector_name: str
    connector_playlist_id: UUID
    playlist_name: str
    image_url: str | None = None
    action_type: AssignmentActionType
    action_value: str
    # How many songs the rule has handled.
    song_count: int = 0
    last_run_at: datetime | None = None
    # False: the user's account no longer shows the playlist.
    accessible: bool = True
    # Since when the service gives no songs for the playlist. It is deleted or empty.
    # Null: the last run read it.
    unreadable_since: datetime | None = None


class AssignmentListResponse(BaseModel):
    data: list[AssignmentSchema]


type RuleSync = Literal["started", "running", "not_started"]


class CreateAssignmentsResponse(BaseModel):
    """The new rules, and the sync that applies them to the songs already there.

    ``operation`` is null unless ``sync`` is ``started``. The rules are saved all the
    same. Where a sync of these rules is ``running``, the next one applies them. Where
    it is ``not_started``, such as on a busy server, the user has to start one.
    """

    assignments: list[AssignmentSchema]
    sync: RuleSync
    operation: OperationStartedResponse | None
    # How many songs of the replaced rules have the new rating now.
    changed_count: int = 0
