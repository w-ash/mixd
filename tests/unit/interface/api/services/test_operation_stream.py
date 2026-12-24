"""What the stream's log keeps when it drops old frames.

``test_operation_viewers.py`` covers the viewers of a whole run. These are the
cases of the compaction that a playlist import does not reach.
"""

from src.interface.api.services.operation_stream import OperationStream
from tests.fixtures.streams import StreamReader


def _tick(stream: OperationStream, times: int) -> None:
    for current in range(times):
        stream.publish("progress", {"operation_id": "run", "current": current})


async def _seen(stream: OperationStream) -> list[tuple[str, dict]]:
    """Every frame but the run's own ticks."""
    return [
        (frame["event"], frame["data"])
        for frame in await StreamReader(stream).drain()
        if frame["event"] != "progress"
    ]


async def test_a_finished_file_keeps_its_counts_but_not_its_phases():
    """An export's file reports no outcome: its counts are what the list shows."""
    stream = OperationStream("user")
    file, phase = {"operation_id": "file-1"}, {"operation_id": "resolve-1"}
    stream.publish("sub_operation_started", file)
    stream.publish("sub_operation_started", phase)
    stream.publish("sub_progress", phase | {"current": 1, "outcome": None})
    stream.publish("sub_operation_completed", phase)
    stream.publish("sub_operation_completed", file | {"counts": {"track_plays": 7}})
    stream.publish("sub_operation_completed", {"operation_id": "other-phase"})

    _tick(stream, 2000)

    assert await _seen(stream) == [
        ("sub_operation_started", file),
        ("sub_operation_completed", file | {"counts": {"track_plays": 7}}),
        ("sub_operation_completed", {"operation_id": "other-phase"}),
    ]


async def test_a_viewer_that_was_away_learns_that_its_phase_ended():
    """Without the ending, the card shows the finished phase until the next one."""
    stream = OperationStream("user")
    reader = StreamReader(stream)
    stream.publish("sub_operation_started", {"operation_id": "phase-1"})
    assert len(await reader.drain()) == 1

    stream.publish("sub_operation_completed", {"operation_id": "phase-1"})
    _tick(stream, 2000)

    missed = await reader.drain()
    assert (missed[0]["event"], missed[0]["data"]) == (
        "sub_operation_completed",
        {"operation_id": "phase-1"},
    )


async def test_every_workflow_node_keeps_its_latest_status():
    stream = OperationStream("user")
    for status in ("running", "completed"):
        for node in ("source", "filter"):
            stream.publish("node_status", {"node_id": node, "status": status})

    _tick(stream, 2000)

    assert await _seen(stream) == [
        ("node_status", {"node_id": "source", "status": "completed"}),
        ("node_status", {"node_id": "filter", "status": "completed"}),
    ]
