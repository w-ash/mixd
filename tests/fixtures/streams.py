"""Producers and readers for the operation streams that the API serves."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, Mock

from src.application.services.progress_broker import get_progress_broker
from src.interface.api.services.operation_stream import OperationStream, StreamFrame
from src.interface.api.services.progress import (
    SSEProgressSubscriber,
    get_operation_registry,
)


@asynccontextmanager
async def broker_wired_to_streams() -> AsyncGenerator[None]:
    """Route broker events to the streams, as the app's startup does."""
    broker = get_progress_broker()
    subscription = await broker.subscribe(
        SSEProgressSubscriber(get_operation_registry())
    )
    try:
        yield
    finally:
        await broker.unsubscribe(subscription)


def viewer_request(
    *, disconnected: bool = False, last_event_id: str | None = None
) -> Any:
    """A Request stand-in exposing only what the stream route touches."""
    request = Mock()
    request.is_disconnected = AsyncMock(return_value=disconnected)
    request.headers = {"Last-Event-ID": last_event_id} if last_event_id else {}
    return request


async def read_to_end(frames: AsyncIterator[Any]) -> list[Any]:
    """Read a connection that is expected to end on its own."""
    async with asyncio.timeout(5):
        return [frame async for frame in frames]


class StreamReader:
    """Reads what is on an operation's stream, without waiting for more."""

    def __init__(self, stream: OperationStream) -> None:
        self._stream = stream
        self._last_seq = 0

    async def drain(self) -> list[dict]:
        """Every frame since the last drain, as ``{"id", "event", "data"}``."""
        frames: list[dict] = []
        while (frame := await self._next()) is not None:
            self._last_seq = frame.seq
            frames.append({
                "id": frame.event_id,
                "event": frame.event,
                "data": dict(frame.data),
            })
        return frames

    async def _next(self) -> StreamFrame | None:
        waiting = asyncio.create_task(self._stream.next_after(self._last_seq))
        await asyncio.sleep(0)
        if waiting.done():
            return waiting.result()
        waiting.cancel()
        return None
