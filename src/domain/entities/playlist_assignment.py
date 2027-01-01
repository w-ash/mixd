"""Playlist assignment domain entities. The interfaces call an assignment a rule.

An assignment binds a cached connector playlist to a metadata action
(``set_preference`` or ``add_tag``). One ConnectorPlaylist can carry one rating
and several tags: a "Workout Starred" playlist might assign both
``set_preference=star`` AND ``add_tag=context:workout``.

Assignments target the cached connector playlist directly so users can
declare meaning without forking into a canonical Mixd Playlist.
"""

from datetime import datetime
from typing import Final, Literal
from uuid import UUID, uuid7

from attrs import define, field

from .preference import PREFERENCE_STATES, PreferenceState
from .shared import utc_now_factory
from .tag import normalize_tag

type AssignmentActionType = Literal["set_preference", "add_tag"]

type ReplacedRatings = Literal["change", "keep"]
"""What happens to the songs that still have the rating of a replaced rule."""

# Typing the element as the literal alias forces pyright to reject any
# typo'd value here at type-check time — keeping the runtime frozenset
# in sync with the type alias without runtime ``get_args`` introspection
# (which trips the strict reportAny rule on PEP 695 ``__value__``).
ASSIGNMENT_ACTION_TYPES: Final[frozenset[AssignmentActionType]] = frozenset({
    "set_preference",
    "add_tag",
})


def as_replaced_ratings(raw: str) -> ReplacedRatings:
    """Return the choice, or raise ``ValueError``."""
    match raw:
        case "change" | "keep":
            return raw
        case _:
            raise ValueError(f"replaced_ratings must be change or keep, got {raw!r}")


def as_rating(raw: str) -> PreferenceState:
    """Return the value as a rating, or raise ``ValueError``."""
    for rating in PREFERENCE_STATES:
        if rating == raw:
            return rating
    raise ValueError(
        f"action_value for set_preference must be one of "
        f"{', '.join(PREFERENCE_STATES)}, got {raw!r}"
    )


def validate_action_value(action_type: AssignmentActionType, raw: str) -> str:
    """Return the canonical ``action_value`` or raise ``ValueError``.

    Tags get normalized; preferences must already be a valid literal.
    Single source of truth for API schema, CLI helper, and the domain
    constructor.
    """
    match action_type:
        case "set_preference":
            return as_rating(raw)
        case "add_tag":
            return normalize_tag(raw)


@define(frozen=True, slots=True)
class PlaylistAssignment:
    """One metadata action applied to every track in a connector playlist."""

    user_id: str
    connector_playlist_id: UUID
    action_type: AssignmentActionType
    action_value: str
    # When it last read its playlist. A run that got no answer doesn't count.
    last_run_at: datetime | None = None
    id: UUID = field(factory=uuid7)

    def __attrs_post_init__(self) -> None:
        canonical = validate_action_value(self.action_type, self.action_value)
        if canonical != self.action_value:
            object.__setattr__(self, "action_value", canonical)

    @classmethod
    def create(
        cls,
        *,
        user_id: str,
        connector_playlist_id: UUID,
        action_type: AssignmentActionType,
        raw_action_value: str,
        id: UUID | None = None,
    ) -> PlaylistAssignment:
        """Build from a raw action value. Equivalent to direct construction
        but reads more clearly when the input is known to be unnormalized."""
        return cls(
            user_id=user_id,
            connector_playlist_id=connector_playlist_id,
            action_type=action_type,
            action_value=raw_action_value,
            id=id if id is not None else uuid7(),
        )

    def as_preference_state(self) -> PreferenceState:
        """Return ``action_value`` as a typed ``PreferenceState``.

        Caller must have already checked ``action_type == "set_preference"``.
        """
        if self.action_type != "set_preference":
            raise ValueError(
                f"as_preference_state() called on action_type={self.action_type!r}"
            )
        return as_rating(self.action_value)

    def as_tag(self) -> str:
        """Return ``action_value`` as a normalized tag string."""
        if self.action_type != "add_tag":
            raise ValueError(f"as_tag() called on action_type={self.action_type!r}")
        return self.action_value


@define(frozen=True, slots=True)
class PlaylistAssignmentMember:
    """A song that a rule has handled. A rule never forgets one.

    This is what tells an entry that is new from one whose rating or tag the user has
    changed since.

    ``user_id`` is denormalized from the parent assignment for direct-query
    RLS isolation.
    """

    user_id: str
    assignment_id: UUID
    track_id: UUID
    # When the rule handled the song.
    synced_at: datetime = field(factory=utc_now_factory)
    # When the song was added to the playlist, if the service said so then.
    added_at: datetime | None = None
    id: UUID = field(factory=uuid7)

    def was_added_again(self, added_at: datetime | None) -> bool:
        """Whether an entry with this date came after the one that was handled.

        An entry without a date can be the same one, so it did not.
        """
        return added_at is not None and added_at > (self.added_at or self.synced_at)


@define(frozen=True, slots=True, kw_only=True)
class RestoredRule:
    """The rule that should come back, and the one that stands on its playlist now.

    They differ if the user made another one since, which keeps the place.
    """

    asked: PlaylistAssignment
    standing: PlaylistAssignment


@define(frozen=True, slots=True, kw_only=True)
class PlaylistRuleSummary:
    """One rule, with what a list of rules shows of its playlist."""

    id: UUID
    connector_name: str
    connector_playlist_id: UUID
    playlist_name: str
    image_url: str | None
    action_type: AssignmentActionType
    action_value: str
    song_count: int
    last_run_at: datetime | None
    # Since when the service gives no songs for the playlist. It is deleted or empty.
    unreadable_since: datetime | None
    # False: the user's account no longer shows the playlist.
    accessible: bool
