"""Track preference domain entities.

Preferences represent the user's opinion about a track: hmm (undecided),
nah (rejected), skip (fine, but not needed), yah (approved), or star (highly
curated). Each preference
carries the source timestamp from when the opinion was formed, and every
change is logged in an append-only event record.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Final, Literal
from uuid import UUID, uuid7

from attrs import define, field

from .shared import utc_now_factory
from .sourced_metadata import MetadataSource

type PreferenceState = Literal["hmm", "nah", "skip", "yah", "star"]

# Ordering for conflict resolution and sorting. Higher = stronger opinion.
PREFERENCE_ORDER: Final[dict[PreferenceState, int]] = {
    "nah": 0,
    "skip": 1,
    "hmm": 2,
    "yah": 3,
    "star": 4,
}

# From the strongest opinion to the weakest, as the interfaces list them.
PREFERENCE_STATES: Final[tuple[PreferenceState, ...]] = tuple(
    sorted(PREFERENCE_ORDER, key=PREFERENCE_ORDER.__getitem__, reverse=True)
)

type LikeMeans = Literal["yah", "star"]
"""What a like on a service means: the rating that a new like gives at least, and the
lowest one that mixd sends there as a like."""

# The user listened and turned the song down.
TURNED_DOWN: Final[frozenset[PreferenceState]] = frozenset({"nah", "skip"})


def states_from(lowest: PreferenceState) -> tuple[PreferenceState, ...]:
    """This rating and each stronger one, the strongest first."""
    return PREFERENCE_STATES[: PREFERENCE_STATES.index(lowest) + 1]


@define(frozen=True, slots=True)
class TrackPreference:
    """Current preference state for a user+track pair.

    Callers must pass ``preferred_at`` explicitly: manual actions use
    ``datetime.now(UTC)``; service imports use the original ``liked_at``
    from the source so temporal history is preserved.
    """

    user_id: str
    track_id: UUID
    state: PreferenceState
    source: MetadataSource
    preferred_at: datetime
    updated_at: datetime = field(factory=utc_now_factory)
    id: UUID = field(factory=uuid7)


@define(frozen=True, slots=True)
class PreferenceEvent:
    """Append-only record of a preference change.

    ``old_state`` is ``None`` for the first preference on a track.
    ``new_state`` is ``None`` when the preference is being removed.
    Events are never updated or deleted.
    """

    user_id: str
    track_id: UUID
    old_state: PreferenceState | None
    new_state: PreferenceState | None
    source: MetadataSource
    preferred_at: datetime
    id: UUID = field(factory=uuid7)


def resolve_preference_change(
    existing: TrackPreference | None,
    new_state: PreferenceState,
    new_source: MetadataSource,
    *,
    signal_at: datetime | None,
) -> bool:
    """Decide whether a proposed preference change should be applied.

    An automatic change is a signal from a service: the user liked the song there, or
    added it to a playlist with a rule. ``signal_at`` is when; None: nobody knows.

    The first rule that fits decides:
      - No preference yet → apply.
      - Same state → no-op, except that a manual choice makes it the user's own.
      - Manual choice → apply, also to a weaker state (the user's newer opinion).
      - An automatic ``hmm`` over a decision → no-op.
      - A decision over an automatic ``hmm`` → apply.
      - A stronger state → apply, also over a manual choice, except a ``nah`` or
        ``skip`` that the user gave at the same time or later.
      - Otherwise → no-op.
    """
    if existing is None:
        return True
    if new_source == "manual":
        return existing.state != new_state or existing.source != "manual"
    if new_state in (existing.state, "hmm"):
        return False
    if existing.state == "hmm" and existing.source != "manual":
        return True
    is_stronger = PREFERENCE_ORDER[new_state] > PREFERENCE_ORDER[existing.state]
    return is_stronger and not turned_down_since(existing, signal_at)


def turned_down_since(
    existing: TrackPreference | None, signal_at: datetime | None
) -> bool:
    """Whether the user rated the song ``nah`` or ``skip`` by hand since the signal.

    Without a date, such a rating always stands.
    """
    return (
        existing is not None
        and existing.source == "manual"
        and existing.state in TURNED_DOWN
        and (signal_at is None or existing.preferred_at >= signal_at)
    )


def plan_preference_changes(
    desired: Mapping[UUID, tuple[PreferenceState | None, datetime | None]],
    existing: Mapping[UUID, TrackPreference],
    *,
    user_id: str,
    source: MetadataSource,
    undated_since: datetime | None = None,
) -> tuple[list[TrackPreference], list[PreferenceEvent]]:
    """Give the preferences to store and one event per actual change.

    ``desired`` maps each track to its new state and when that opinion was
    formed. A ``None`` state clears the preference: the change has an event
    whose ``new_state`` is ``None``, and no preference to store. A change without a
    date is dated now. ``undated_since`` is a time that no such change is older than,
    if the caller knows one.
    """
    now = utc_now_factory()
    to_set: list[TrackPreference] = []
    events: list[PreferenceEvent] = []
    for track_id, (state, formed_at) in desired.items():
        preferred_at = formed_at or now
        current = existing.get(track_id)
        if state is None:
            if current is None:
                continue
        elif resolve_preference_change(
            current, state, source, signal_at=formed_at or undated_since
        ):
            to_set.append(
                TrackPreference(
                    user_id=user_id,
                    track_id=track_id,
                    state=state,
                    source=source,
                    preferred_at=preferred_at,
                )
            )
        else:
            continue
        events.append(
            PreferenceEvent(
                user_id=user_id,
                track_id=track_id,
                old_state=current.state if current else None,
                new_state=state,
                source=source,
                preferred_at=preferred_at,
            )
        )
    return to_set, events
