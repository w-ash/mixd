"""Playlist assignment domain entities. The interfaces call an assignment a rule.

An assignment binds a cached connector playlist to a metadata action
(``set_preference`` or ``add_tag``). One ConnectorPlaylist can carry one rating
and several tags: a "Workout Starred" playlist might assign both
``set_preference=star`` AND ``add_tag=context:workout``.

Assignments target the cached connector playlist directly so users can
declare meaning without forking into a canonical Mixd Playlist.
"""

from collections.abc import Mapping, Set as AbstractSet
from datetime import datetime
from typing import Final, Literal, cast
from uuid import UUID, uuid7

from attrs import define, field

from .preference import (
    PREFERENCE_STATES,
    PreferenceEvent,
    PreferenceState,
    TrackPreference,
)
from .shared import utc_now_factory
from .sourced_metadata import MetadataSource
from .tag import normalize_tag

type AssignmentActionType = Literal["set_preference", "add_tag"]

# Typing the element as the literal alias forces pyright to reject any
# typo'd value here at type-check time — keeping the runtime frozenset
# in sync with the type alias without runtime ``get_args`` introspection
# (which trips the strict reportAny rule on PEP 695 ``__value__``).
ASSIGNMENT_ACTION_TYPES: Final[frozenset[AssignmentActionType]] = frozenset({
    "set_preference",
    "add_tag",
})


def validate_action_value(action_type: AssignmentActionType, raw: str) -> str:
    """Return the canonical ``action_value`` or raise ``ValueError``.

    Tags get normalized; preferences must already be a valid literal.
    Single source of truth for API schema, CLI helper, and the domain
    constructor.
    """
    match action_type:
        case "set_preference":
            if raw not in PREFERENCE_STATES:
                raise ValueError(
                    f"action_value for set_preference must be one of "
                    f"{', '.join(PREFERENCE_STATES)}, got {raw!r}"
                )
            return raw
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
    # The first run gives nothing: it takes the songs that it finds for handled.
    only_songs_added_later: bool = False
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
        only_songs_added_later: bool = False,
        id: UUID | None = None,
    ) -> PlaylistAssignment:
        """Build from a raw action value. Equivalent to direct construction
        but reads more clearly when the input is known to be unnormalized."""
        return cls(
            user_id=user_id,
            connector_playlist_id=connector_playlist_id,
            action_type=action_type,
            action_value=raw_action_value,
            only_songs_added_later=only_songs_added_later,
            id=id if id is not None else uuid7(),
        )

    def as_preference_state(self) -> PreferenceState:
        """Return ``action_value`` as a typed ``PreferenceState``.

        Caller must have already checked ``action_type == "set_preference"``;
        the value is provably a valid literal because ``validate_action_value``
        ran at construction.
        """
        if self.action_type != "set_preference":
            raise ValueError(
                f"as_preference_state() called on action_type={self.action_type!r}"
            )
        return cast(PreferenceState, self.action_value)

    def as_tag(self) -> str:
        """Return ``action_value`` as a normalized tag string."""
        if self.action_type != "add_tag":
            raise ValueError(f"as_tag() called on action_type={self.action_type!r}")
        return self.action_value


@define(frozen=True, slots=True)
class PlaylistAssignmentMember:
    """A song that a rule has handled and last found in its playlist.

    A rule handles a song once. So this is what tells an entry that is new from one
    whose rating or tag the user has changed since.

    ``user_id`` is denormalized from the parent assignment for direct-query
    RLS isolation.
    """

    user_id: str
    assignment_id: UUID
    track_id: UUID
    # When the rule handled the song.
    synced_at: datetime = field(factory=utc_now_factory)
    id: UUID = field(factory=uuid7)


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
    # False: the user's account no longer shows the playlist.
    accessible: bool


type DatedRating = tuple[PreferenceState, datetime]


def plan_ratings_after_leaving(
    left: Mapping[UUID, AbstractSet[PreferenceState]],
    current: Mapping[UUID, TrackPreference],
    *,
    held: Mapping[UUID, DatedRating],
    by_hand: Mapping[UUID, DatedRating],
    liked: Mapping[UUID, DatedRating],
    user_id: str,
    now: datetime,
) -> tuple[list[TrackPreference], list[PreferenceEvent]]:
    """Give the ratings to store, and one event per change, for songs that left.

    ``left`` maps each song to the ratings of the rules whose playlist it left.
    ``held`` is the strongest rating among the rules that still hold it, ``by_hand``
    the user's own from before the rule, and ``liked`` what its likes are worth.

    Only a rating that such a rule gave changes: not one by hand, and not one that a
    removed rule gave. It becomes that of ``held``, else ``by_hand``, else ``liked``.
    An ``hmm`` of ``held`` comes last. Without any, the song loses its rating: the
    event has no ``new_state``, and there is nothing to store.
    """
    to_set: list[TrackPreference] = []
    events: list[PreferenceEvent] = []
    for track_id, ratings in left.items():
        rated = current.get(track_id)
        if (
            rated is None
            or rated.source != "playlist_assignment"
            or rated.state not in ratings
        ):
            continue
        rule = held.get(track_id)
        source: MetadataSource = "playlist_assignment"
        new = rule
        if rule is None or rule[0] == "hmm":
            if track_id in by_hand:
                new, source = by_hand[track_id], "manual"
            elif track_id in liked:
                new, source = liked[track_id], "service_import"
        if new is not None and new[0] == rated.state and new is rule:
            continue
        state, preferred_at = new or (None, now)
        if state is not None:
            to_set.append(
                TrackPreference(
                    user_id=user_id,
                    track_id=track_id,
                    state=state,
                    source=source,
                    preferred_at=preferred_at,
                )
            )
        events.append(
            PreferenceEvent(
                user_id=user_id,
                track_id=track_id,
                old_state=rated.state,
                new_state=state,
                source=source,
                preferred_at=preferred_at,
            )
        )
    return to_set, events
