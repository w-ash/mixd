"""The edits that turn one playlist into another, and what a service did with them.

``plan_playlist_edits`` is the only planner, and what the user sees change is counted
by its edits. A push sends the ones of ``plan_whole_song_edits``, one after the other.
"""

from bisect import bisect_left
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from enum import Enum
from uuid import UUID

from attrs import define


class PlaylistEditType(Enum):
    """What one edit does to a playlist."""

    ADD = "add"
    REMOVE = "remove"
    MOVE = "move"


@define(frozen=True, slots=True)
class PlaylistSlot:
    """One place in a playlist: mixd's song, and the id under which it is there."""

    song: UUID
    song_id: str


@define(frozen=True, slots=True)
class PlaylistEdit:
    """One edit. Its positions are right at the moment it runs, after those before it."""

    type: PlaylistEditType
    slot: PlaylistSlot
    # Where the song stands after the edit, or stood before a removal.
    position: int
    # Where a song that moves stood before the edit.
    from_position: int | None = None

    @property
    def song_id(self) -> str:
        return self.slot.song_id


@define(frozen=True, slots=True)
class Sent:
    """How far a write is, in songs or in edits.

    The first ``done`` are at the service. The next ``in_doubt`` went out in a request
    that has no answer yet, or never got one.
    """

    done: int
    in_doubt: int = 0


# An adapter tells it before and after each request, so that a write that is cut off
# can still say what it did.
type SentReport = Callable[[Sent], None]


def nobody_asked(_: Sent) -> None:
    """The report of a write that nobody watches."""


@define(frozen=True, slots=True)
class SongsAdded:
    """What a service did with songs to add at the end. They go out in order.

    ``error`` says why it stopped early. The first ``added`` songs are there. The next
    ``may_be_there`` ones went out in a request that got no answer.
    """

    added: int
    may_be_there: int = 0
    error: str | None = None


@define(frozen=True, slots=True)
class PlaylistOpsOutcome:
    """What a service did with a list of edits. They run in order.

    ``error`` says why it stopped early: ``applied`` edits are made, and the ones after
    the edit that failed were not sent.
    """

    applied: int
    snapshot_id: str | None = None
    error: str | None = None


def _longest_run_in_order(positions: Sequence[int]) -> set[int]:
    """The indices of a longest increasing run in a list of distinct numbers."""
    tails: list[int] = []
    tail_index: list[int] = []
    before = [-1] * len(positions)
    for i, position in enumerate(positions):
        length = bisect_left(tails, position)
        if length == len(tails):
            tails.append(position)
            tail_index.append(i)
        else:
            tails[length] = position
            tail_index[length] = i
        before[i] = tail_index[length - 1] if length else -1
    run: set[int] = set()
    i = tail_index[-1] if tail_index else -1
    while i != -1:
        run.add(i)
        i = before[i]
    return run


def plan_playlist_edits(
    current: Sequence[PlaylistSlot | None], target: Sequence[PlaylistSlot]
) -> list[PlaylistEdit]:
    """Plan the fewest removals, additions and moves from ``current`` to ``target``.

    ``None`` is an entry that mixd doesn't know. It stays, and counts as a place. Each
    copy of a repeated song counts on its own.

    It removes from the back, so that no removal moves another one. The longest run
    that is in order stays; every other song goes right after the one before it.
    """
    free: defaultdict[UUID, deque[int]] = defaultdict(deque)
    for at, slot in enumerate(current):
        if slot is not None:
            free[slot.song].append(at)
    # For each song of the target, the entry of ``current`` that it takes.
    taken = [free[slot.song].popleft() if free[slot.song] else None for slot in target]
    used = {at for at in taken if at is not None}

    edits = [
        PlaylistEdit(PlaylistEditType.REMOVE, slot, at)
        for at, slot in reversed(list(enumerate(current)))
        if slot is not None and at not in used
    ]

    known = [(k, at) for k, at in enumerate(taken) if at is not None]
    in_order = _longest_run_in_order([at for _, at in known])
    stays = {k for i, (k, _) in enumerate(known) if i in in_order}

    # The playlist as it is when each edit runs. An entry goes by its index in
    # ``current``, and a new song by a negative number.
    work = [at for at, slot in enumerate(current) if slot is None or at in used]
    last = -1
    for k, (slot, at) in enumerate(zip(target, taken, strict=True)):
        if at is None:
            last += 1
            work.insert(last, -1 - k)
            edits.append(PlaylistEdit(PlaylistEditType.ADD, slot, last))
        elif k in stays:
            last = work.index(at, last + 1)
        else:
            stood = work.index(at)
            del work[stood]
            if stood > last:
                last += 1
            work.insert(last, at)
            if stood != last:
                there = current[at] or slot
                edits.append(PlaylistEdit(PlaylistEditType.MOVE, there, last, stood))
    return edits


def plan_whole_song_edits(
    current: Sequence[PlaylistSlot | None], target: Sequence[PlaylistSlot]
) -> list[PlaylistEdit]:
    """Plan edits for a service that removes a song with all its copies.

    If one copy has to go, all of them go first, and the ones that stay are added
    again in their places.
    """
    edits = plan_playlist_edits(current, target)
    gone = {edit.song_id for edit in edits if edit.type is PlaylistEditType.REMOVE}
    if not gone:
        return edits
    removals = [
        PlaylistEdit(PlaylistEditType.REMOVE, slot, at)
        for at, slot in reversed(list(enumerate(current)))
        if slot is not None and slot.song_id in gone
    ]
    rest = [slot for slot in current if slot is None or slot.song_id not in gone]
    return removals + plan_playlist_edits(rest, target)
