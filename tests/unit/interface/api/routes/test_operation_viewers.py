"""What each viewer of one running operation receives.

An Activity row, a page card, the docked chat card and other tabs can all watch
one run. These tests run a real operation through ``run_sse_operation`` and the
progress broker, and read the route's generator as each viewer does.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
from typing import Any
from uuid import uuid4

from fastapi.sse import ServerSentEvent
import pytest

from src.application.services.progress_broker import get_progress_broker
from src.domain.entities.progress import (
    OperationStatus,
    ProgressOperation,
    create_progress_event,
)
from src.interface.api.routes.operations import (
    _require_stream,
    stream_operation_progress,
)
from src.interface.api.services.background import finalize_sse_operation
from src.interface.api.services.progress import get_operation_registry
from src.interface.api.services.sse_operations import run_sse_operation
from tests.fixtures.streams import (
    broker_wired_to_streams,
    read_to_end,
    viewer_request,
)


class _Run:
    """One operation in progress, which the test moves on step by step."""

    def __init__(self) -> None:
        self.operation_id = f"op-{uuid4()}"
        self._finish = asyncio.Event()
        self._started = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._open_children: set[str] = set()

    async def start(self) -> None:
        async def work() -> None:
            self._started.set()
            await self._finish.wait()

        await get_operation_registry().register(self.operation_id, user_id="u1")
        self._task = asyncio.create_task(
            run_sse_operation(
                self.operation_id, work(), operation_type="import_connector_playlists"
            )
        )
        await self._started.wait()

    async def tick(self, current: int, operation_id: str | None = None, **meta) -> None:
        await get_progress_broker().emit_progress(
            create_progress_event(
                operation_id or self.operation_id, current=current, total=9999, **meta
            )
        )

    async def start_child(self, operation_id: str) -> None:
        self._open_children.add(operation_id)
        await get_progress_broker().start_operation(
            ProgressOperation(
                operation_id=operation_id,
                description=operation_id,
                metadata={"parent_operation_id": self.operation_id},
            )
        )

    async def complete_child(self, operation_id: str) -> None:
        self._open_children.discard(operation_id)
        await get_progress_broker().complete_operation(
            operation_id, OperationStatus.COMPLETED
        )

    async def import_item(self, operation_id: str) -> None:
        """A playlist's whole sub-operation, as a playlist import reports it."""
        await self.start_child(operation_id)
        await self.tick(1, operation_id, outcome="succeeded", resolved=12)
        await self.complete_child(operation_id)

    async def finish(self) -> None:
        """End the work; the operation then stays readable for its grace period."""
        self._finish.set()
        await _settle()

    async def close(self) -> None:
        for operation_id in list(self._open_children):
            await self.complete_child(operation_id)
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await finalize_sse_operation(self.operation_id, grace_period_seconds=0.0)


async def _settle() -> None:
    """Let every ready task run."""
    for _ in range(50):
        await asyncio.sleep(0)


@pytest.fixture
async def run() -> AsyncIterator[_Run]:
    async with broker_wired_to_streams():
        running = _Run()
        await running.start()
        try:
            yield running
        finally:
            await running.close()


async def _connect(
    operation_id: str, last_event_id: str | None = None
) -> AsyncIterator[ServerSentEvent]:
    """One viewer's connection to an operation's stream."""
    stream = await _require_stream(operation_id, user_id="u1")
    return stream_operation_progress(
        operation_id, stream, viewer_request(last_event_id=last_event_id)
    )


async def _read(
    viewer: AsyncIterator[ServerSentEvent], count: int
) -> list[ServerSentEvent]:
    async with asyncio.timeout(2):
        return [await anext(viewer) for _ in range(count)]


def _summary(frames: list[ServerSentEvent]) -> list[tuple[str | None, str, object]]:
    """``(event, operation, current)`` for each frame."""
    payloads: list[Any] = [frame.data for frame in frames]
    return [
        (frame.event, data["operation_id"], data.get("current"))
        for frame, data in zip(frames, payloads, strict=True)
    ]


class TestEveryViewer:
    async def test_two_viewers_both_get_every_frame_and_the_end(self, run: _Run):
        viewers = [await _connect(run.operation_id), await _connect(run.operation_id)]
        reads = [asyncio.create_task(read_to_end(viewer)) for viewer in viewers]
        await _settle()

        await run.tick(1)
        await _settle()
        await run.tick(2)
        await run.finish()

        for read in reads:
            assert _summary(await read) == [
                ("started", run.operation_id, None),
                ("progress", run.operation_id, 1),
                ("progress", run.operation_id, 2),
                ("complete", run.operation_id, None),
            ]

    async def test_a_viewer_in_the_grace_period_gets_the_end(self, run: _Run):
        first = asyncio.create_task(read_to_end(await _connect(run.operation_id)))
        await run.finish()
        _ = await first

        late = await read_to_end(await _connect(run.operation_id))

        assert [frame.event for frame in late] == ["started", "complete"]

    async def test_a_resume_repeats_nothing(self, run: _Run):
        await run.tick(1)
        await run.tick(2)
        before = await _read(await _connect(run.operation_id), 2)
        await run.tick(3)
        await run.finish()

        after = await read_to_end(await _connect(run.operation_id, before[-1].id))

        assert _summary(before + after) == [
            ("started", run.operation_id, None),
            ("progress", run.operation_id, 1),
            ("progress", run.operation_id, 2),
            ("progress", run.operation_id, 3),
            ("complete", run.operation_id, None),
        ]


class TestALateViewerOfALongRun:
    """A run that ticks for days, with nobody or somebody at the other end."""

    async def _run_for_days(self, run: _Run) -> None:
        await run.import_item("playlist-1")
        for phase in range(300):
            await run.start_child(f"phase-{phase}")
            await run.tick(phase, f"phase-{phase}")
            await run.tick(phase)
            await run.complete_child(f"phase-{phase}")
        await run.start_child("phase-now")
        for current in range(1, 3000):
            await run.tick(current, "phase-now")

    async def test_draws_the_present_state(self, run: _Run):
        early = await _connect(run.operation_id)
        _ = await _read(early, 1)
        await self._run_for_days(run)
        await run.finish()

        frames = _summary(await read_to_end(await _connect(run.operation_id)))

        assert frames[0] == ("started", run.operation_id, None)
        # The finished playlist keeps its row, and its outcome.
        assert ("sub_progress", "playlist-1", 1) in frames
        assert ("sub_operation_completed", "playlist-1", None) in frames
        # A finished phase has no row, so nothing of it stays.
        assert ("sub_operation_started", "phase-0", None) not in frames
        assert ("sub_operation_started", "phase-now", None) in frames
        assert frames[-2:] == [
            ("sub_progress", "phase-now", 2999),
            ("complete", run.operation_id, None),
        ]
        assert len(frames) < 300

    async def test_a_viewer_that_fell_behind_gets_the_present_and_the_end(
        self, run: _Run
    ):
        slow = await _connect(run.operation_id)
        [started] = await _read(slow, 1)
        await self._run_for_days(run)
        await run.finish()

        rest = await read_to_end(slow)

        assert len(rest) < 300
        assert _summary(rest)[-2:] == [
            ("sub_progress", "phase-now", 2999),
            ("complete", run.operation_id, None),
        ]
        numbers = [int(str(f.id).removeprefix("evt_")) for f in [started, *rest]]
        assert numbers == sorted(set(numbers))
