"""Unit tests for the operations SSE generator's loop exits.

Driven at the generator level rather than through an HTTP client on purpose:
``ASGITransport`` collects the whole response body before returning, so a
transport-level test cannot observe a stream mid-flight — the well-known way
these tests hang forever. Calling the generator directly makes the interleaving
explicit and deterministic, with no sleeps to race against.

The exit under test: a shutdown signal must end the stream even while events are
still arriving. Uvicorn drains in-flight requests *before* running lifespan
shutdown, and the lifespan is what ends the runs — so a connection that only
watches its stream keeps the drain waiting on a stream nobody will end.
"""

from unittest.mock import patch

import src.interface.api.routes.operations as operations_mod
from src.interface.api.routes.operations import stream_operation_progress
from src.interface.api.services.operation_stream import OperationStream
from tests.fixtures.streams import read_to_end, viewer_request


class TestShutdownExit:
    async def test_queued_events_are_delivered_before_the_stream_closes(self) -> None:
        """The flag ends the stream at the next iteration, not mid-delivery.

        The regression this pins: while the check lived in the keepalive branch,
        a stream delivering events faster than the 15s timeout never reached it
        at all.
        """
        stream = OperationStream("user")
        stream.publish("progress", {"current": 1})

        with patch.object(
            operations_mod, "shutdown_requested", side_effect=[False, True]
        ):
            events = await read_to_end(
                stream_operation_progress("op-1", stream, viewer_request())
            )

        assert [event.id for event in events] == ["evt_1"]

    async def test_shutdown_ends_a_stream_with_no_events(self) -> None:
        """Nothing will ever arrive; only the flag can end this stream."""
        stream = OperationStream("user")

        with patch.object(operations_mod, "shutdown_requested", return_value=True):
            events = await read_to_end(
                stream_operation_progress("op-2", stream, viewer_request())
            )

        assert events == []


class TestOtherExits:
    """The shutdown check must not have displaced the pre-existing exits."""

    async def test_a_closed_stream_still_ends_the_connection(self) -> None:
        stream = OperationStream("user")
        stream.publish("progress", {"current": 1})
        stream.close()

        with patch.object(operations_mod, "shutdown_requested", return_value=False):
            events = await read_to_end(
                stream_operation_progress("op-3", stream, viewer_request())
            )

        assert [event.id for event in events] == ["evt_1"]

    async def test_client_disconnect_still_ends_the_stream(self) -> None:
        stream = OperationStream("user")

        with patch.object(operations_mod, "shutdown_requested", return_value=False):
            events = await read_to_end(
                stream_operation_progress(
                    "op-4", stream, viewer_request(disconnected=True)
                )
            )

        assert events == []
