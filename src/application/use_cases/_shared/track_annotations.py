"""What the user wrote on a batch of tracks: the preference and the tags.

Each surface that shows library track rows reads both, so one helper makes the
two queries for a whole batch.
"""

from collections.abc import Sequence
from uuid import UUID

from attrs import define

from src.domain.entities.preference import PreferenceState
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class TrackAnnotations:
    """Preferences and tags by track id. A track with none has no key."""

    preferences: dict[UUID, PreferenceState]
    tags: dict[UUID, list[str]]


async def read_track_annotations(
    track_ids: Sequence[UUID], uow: UnitOfWorkProtocol, *, user_id: str
) -> TrackAnnotations:
    """Read the preferences and tags of a batch, one query each."""
    ids = list(track_ids)
    preferences = await uow.get_preference_repository().get_preferences(
        ids, user_id=user_id
    )
    tags = await uow.get_tag_repository().get_tags(ids, user_id=user_id)
    return TrackAnnotations(
        preferences={
            track_id: preference.state for track_id, preference in preferences.items()
        },
        tags={
            track_id: [entry.tag for entry in entries]
            for track_id, entries in tags.items()
        },
    )
