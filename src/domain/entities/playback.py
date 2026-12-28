"""What a service plays for the user right now, and what the user can do about it."""

from typing import Literal

from attrs import define

type PlaybackAction = Literal["pause", "resume", "next", "previous", "seek"]
"""What the user can do to the playback on their device."""

type PlayingKind = Literal["song", "episode", "advert", "local_file", "unknown"]
"""What kind of thing plays. Only a ``song`` can be tagged or rated."""

type PlaybackState = Literal[
    "playing",
    "paused",
    "nothing",
    "not_connected",
    "reconnect",
    "scope_missing",
    "refused",
    "unavailable",
]
"""What mixd knows about the playback.

``scope_missing``: the sign-in works, but the user gave it before mixd asked for
playback. ``refused``: the service answers that this account or app may not read it.
``unavailable``: no answer now; a later read can work."""

type SteerOutcome = Literal[
    "done",
    "no_device",
    "cannot_control",
    "not_connected",
    "reconnect",
    "scope_missing",
    "no_answer",
    "unavailable",
]
"""How an action ended. ``no_answer``: it was sent once, and it can have worked.
``unavailable``: it did nothing, because the service turned it away for now or mixd
couldn't send it."""


@define(frozen=True, slots=True)
class PlayingItem:
    """The thing that plays. ``song_id`` is the service's own id, for a ``song`` only."""

    kind: PlayingKind
    title: str
    artists: tuple[str, ...] = ()
    image_url: str | None = None
    duration_ms: int | None = None
    url: str | None = None
    song_id: str | None = None


@define(frozen=True, slots=True)
class Playback:
    """One answer of a service that has something playing or paused."""

    is_playing: bool
    item: PlayingItem
    progress_ms: int | None = None
    blocked_actions: frozenset[PlaybackAction] = frozenset()
