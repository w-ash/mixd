"""Pydantic v2 schemas for playlist rules.

A rule gives the songs that are added to a service's playlist a rating or a tag.
The domain calls it a ``PlaylistAssignment``.
"""

from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.domain.entities.playlist_assignment import (
    AssignmentActionType,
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
    # Leave the songs that are in the playlists now as they are, and give the
    # rating or tag only to songs added later. Undo of a removed rule asks this,
    # because the songs kept what the rule gave them.
    only_songs_added_later: bool = False

    @model_validator(mode="after")
    def _normalize_action_value(self) -> Self:
        self.action_value = validate_action_value(self.action_type, self.action_value)
        return self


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
    # How many songs the rule has handled and still finds in the playlist.
    song_count: int = 0
    last_run_at: datetime | None = None
    # False: the user's account no longer shows the playlist.
    accessible: bool = True


class AssignmentListResponse(BaseModel):
    data: list[AssignmentSchema]


class CreateAssignmentsResponse(BaseModel):
    """The new rules, and the sync that applies them to the songs already there.

    ``operation`` is null when a sync of these rules is running already. The rules
    are saved, and the next run applies them.
    """

    assignments: list[AssignmentSchema]
    operation: OperationStartedResponse | None
