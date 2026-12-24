"""One operation's SSE frames, for any number of viewers.

The stream is one numbered log. A viewer is only its place in that log: the
number of the last frame it has. So viewers cannot take frames from each other,
a viewer that connects late reads from the start, ``Last-Event-ID`` is the same
place sent by the client, and a slow or vanished viewer holds no memory.

A run can last for days, so the log is compacted: old frames stay only while
they still describe the present.
"""

import asyncio
from bisect import bisect_right
from collections.abc import Mapping
from typing import Final

from attrs import define

from src.config.constants import WorkflowConstants

# The newest frames are never compacted. A viewer that is fewer frames behind
# than this gets each one.
_RECENT_FRAMES: Final = 100


@define(frozen=True, slots=True)
class StreamFrame:
    """One SSE event, numbered by its stream."""

    seq: int
    event: str
    data: Mapping[str, object]

    @property
    def event_id(self) -> str:
        """The SSE ``id``, which a client sends back as ``Last-Event-ID``."""
        return f"evt_{self.seq}"


def _present_state(frames: list[StreamFrame]) -> list[StreamFrame]:
    """Return the frames that still describe the present, in order.

    A later frame about the same subject replaces an earlier one, but a tick does
    not replace the outcome that an item reported.

    A finished sub-operation goes, unless it is an item that a viewer lists: one
    that reported an outcome, or that was a run and ended with counts. The last
    ending of the others stays, to clear the sub-operation that a viewer shows.
    """
    ended: set[object] = set()
    items: set[object] = set()
    for frame in frames:
        operation_id = frame.data.get("operation_id")
        if frame.event == WorkflowConstants.SSE_EVENT_SUB_OPERATION_COMPLETED:
            ended.add(operation_id)
        if frame.data.get("outcome") is not None or "counts" in frame.data:
            items.add(operation_id)

    latest: dict[tuple[object, ...], StreamFrame] = {}
    for frame in frames:
        operation_id = frame.data.get("operation_id")
        subject: tuple[object, ...]
        if operation_id not in ended or operation_id in items:
            subject = (
                frame.event,
                operation_id,
                frame.data.get("node_id"),
                frame.data.get("outcome"),
            )
        elif frame.event == WorkflowConstants.SSE_EVENT_SUB_OPERATION_COMPLETED:
            subject = (frame.event,)
        else:
            continue
        # Removed first, so that the dict stays in frame order.
        _ = latest.pop(subject, None)
        latest[subject] = frame
    return list(latest.values())


class OperationStream:
    """The numbered log of one operation's SSE frames, for the user who runs it."""

    def __init__(self, user_id: str) -> None:
        self.user_id: str = user_id
        self._frames: list[StreamFrame] = []
        self._last_seq: int = 0
        self._compact_at: int = 2 * _RECENT_FRAMES
        self._closed: bool = False
        self._changed: asyncio.Event = asyncio.Event()

    def publish(self, event: str, data: Mapping[str, object]) -> None:
        """Add one frame and wake every viewer."""
        self._last_seq += 1
        self._frames.append(StreamFrame(self._last_seq, event, data))
        if len(self._frames) >= self._compact_at:
            self._compact()
        self._wake_viewers()

    def close(self) -> None:
        """Let each viewer end once it has read the last frame."""
        self._closed = True
        self._wake_viewers()

    async def next_after(self, seq: int) -> StreamFrame | None:
        """Wait for the first frame after ``seq``; None when the stream ended."""
        while True:
            index = bisect_right(self._frames, seq, key=lambda frame: frame.seq)
            if index < len(self._frames):
                return self._frames[index]
            if self._closed:
                return None
            _ = await self._changed.wait()

    def _compact(self) -> None:
        recent = self._frames[-_RECENT_FRAMES:]
        self._frames = [
            frame for frame in _present_state(self._frames) if frame.seq < recent[0].seq
        ] + recent
        self._compact_at = len(self._frames) + _RECENT_FRAMES

    def _wake_viewers(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()
