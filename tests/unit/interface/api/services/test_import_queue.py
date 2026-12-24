"""Unit tests for the GDPR import queue sequencer (``import_queue``).

Pins the queue's four load-bearing properties: strictly sequential drain
(entry N+1 launches only on N's terminal callback, and a failed entry does not
stop the loop), the one-slot concurrency invariant (a whole queue charges the
shared cap exactly once, leaving room for unrelated operations), cancel
semantics (pending entries cancelled + unlinked, the running one untouched),
and the startup sweep of orphaned queue temp dirs.

``launch_sse_operation`` is patched on the queue module — the launcher's own
behavior is pinned in ``test_sse_operations.py``; here it is a hand-cranked
seam whose captured ``on_terminal`` callbacks drive the drain deterministically.
"""

import asyncio
import contextlib
from pathlib import Path
import time
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
import pytest
import structlog.testing

from src.interface.api.schemas.imports import (
    OperationStartedResponse,
    QueueEntryStatus,
)
from src.interface.api.services import import_queue, sse_operations
from src.interface.api.services.import_queue import (
    IMPORT_QUEUE_TMPDIR_PREFIX,
    ImportQueue,
    QueueEntry,
    any_queue_undrained,
    cancel_pending,
    cleanup_orphaned_queue_dirs,
    start_queue,
    streaming_upload,
    uploads_streaming,
)


@pytest.fixture(autouse=True)
def _clean_queue_state():
    """The registry and the slot set are module-global; leak nothing across tests."""
    import_queue._queues.clear()
    sse_operations._active_operations.clear()
    yield
    import_queue._queues.clear()
    sse_operations._active_operations.clear()


async def _yield_loop(rounds: int = 10) -> None:
    """Give the drain task enough scheduler turns to reach its next await."""
    for _ in range(rounds):
        await asyncio.sleep(0)


class _CapturedLaunch:
    """Fake ``launch_sse_operation`` recording each call's on_terminal hook."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.terminals: list = []

    async def __call__(self, **kwargs: object) -> OperationStartedResponse:
        self.calls.append(kwargs)
        self.terminals.append(kwargs["on_terminal"])
        return OperationStartedResponse(
            operation_id=f"op-{len(self.calls)}", run_id=str(uuid4())
        )


def _entries(tmp_path: Path, count: int) -> list[QueueEntry]:
    entries = []
    for position in range(count):
        path = tmp_path / f"{position:03d}.json"
        path.write_bytes(b"[]")
        entries.append(
            QueueEntry(filename=f"file-{position}.json", position=position, path=path)
        )
    return entries


class TestQueueDrainOrder:
    async def test_next_entry_launches_only_on_previous_terminal(self, tmp_path):
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 3)
            )
            await _yield_loop()

            # Only the first entry has launched; the rest wait their turn.
            assert len(launcher.calls) == 1
            assert queue.entries[0].status == "running"
            assert queue.entries[0].operation_id == "op-1"
            assert queue.entries[0].run_id is not None
            assert queue.entries[1].status == "queued"

            launcher.terminals[0]("complete", None)
            await _yield_loop()
            assert len(launcher.calls) == 2
            assert queue.entries[0].status == "complete"
            assert queue.entries[1].status == "running"

            launcher.terminals[1]("complete", None)
            await _yield_loop()
            launcher.terminals[2]("complete", None)
            await _yield_loop()

        assert [e.status for e in queue.entries] == ["complete"] * 3
        assert queue.is_drained

    async def test_failed_entry_does_not_stop_the_queue(self, tmp_path):
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 3)
            )
            await _yield_loop()
            launcher.terminals[0]("error", None)
            await _yield_loop()

            # The failure is recorded and the remainder still runs.
            assert queue.entries[0].status == "error"
            assert len(launcher.calls) == 2

            launcher.terminals[1]("partial", None)
            await _yield_loop()
            launcher.terminals[2]("complete", None)
            await _yield_loop()

        assert [e.status for e in queue.entries] == ["error", "partial", "complete"]

    async def test_drain_removes_the_queue_tmpdir(self, tmp_path):
        tmpdir = tmp_path / "queue-dir"
        tmpdir.mkdir()
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            _ = await start_queue(
                user_id="u1", tmpdir=tmpdir, entries=_entries(tmpdir, 1)
            )
            await _yield_loop()
            launcher.terminals[0]("complete", None)
            await _yield_loop()

        assert not tmpdir.exists()

    async def test_launch_failure_marks_entry_error_and_continues(self, tmp_path):
        calls: list[int] = []
        terminals: list = []

        async def flaky_launch(**kwargs: object) -> OperationStartedResponse:
            calls.append(len(calls))
            if len(calls) == 1:
                raise RuntimeError("audit row write failed")
            terminals.append(kwargs["on_terminal"])
            return OperationStartedResponse(operation_id="op", run_id=None)

        entries = _entries(tmp_path, 2)
        with patch.object(import_queue, "launch_sse_operation", flaky_launch):
            queue = await start_queue(user_id="u1", tmpdir=tmp_path, entries=entries)
            await _yield_loop()

            assert queue.entries[0].status == "error"
            assert not entries[0].path.exists()

            terminals[0]("complete", None)
            await _yield_loop()

        assert queue.entries[1].status == "complete"


class TestOneSlotInvariant:
    async def test_whole_queue_holds_exactly_one_slot(self, tmp_path):
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 13)
            )
            await _yield_loop()

            token = import_queue._queue_slot_token(queue.queue_id)
            # Drive several entries through: the set never grows past the token.
            for index in range(4):
                assert sse_operations._active_operations == {token}
                assert launcher.calls[index]["occupies_slot"] is False
                launcher.terminals[index]("complete", None)
                await _yield_loop()

            # An unrelated import launched mid-queue is NOT rejected: with the
            # queue token holding one of three slots, the shared 429 check
            # still sees free capacity.
            with (
                patch.object(
                    sse_operations, "start_run", new=AsyncMock(return_value=uuid4())
                ),
                patch.object(sse_operations, "get_progress_broker"),
            ):
                (
                    operation_id,
                    _run_id,
                    _emitter,
                ) = await sse_operations.prepare_sse_operation_with_emitter(
                    user_id="u1", operation_type="import_lastfm_history"
                )
            await sse_operations.get_operation_registry().unregister(operation_id)

            for index in range(4, 13):
                launcher.terminals[index]("complete", None)
                await _yield_loop()

        # Drain released the queue's own token.
        assert sse_operations._active_operations == set()

    async def test_start_queue_429s_when_every_slot_is_held(self, tmp_path):
        for taken in range(sse_operations.SSEConstants.MAX_CONCURRENT_OPERATIONS):
            sse_operations._active_operations.add(f"other-{taken}")

        with pytest.raises(HTTPException) as exc_info:
            await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
            )

        assert exc_info.value.status_code == 429
        # A rejected queue is not registered — the user can retry immediately.
        assert import_queue.get_queue("u1") is None


class TestQueueRegistry:
    async def test_active_predecessor_makes_start_queue_409(self, tmp_path):
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            _ = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
            )
            await _yield_loop()

            with pytest.raises(HTTPException) as exc_info:
                await start_queue(user_id="u1", tmpdir=tmp_path, entries=[])
            assert exc_info.value.status_code == 409

            launcher.terminals[0]("complete", None)
            await _yield_loop()

    async def test_drained_predecessor_is_replaced(self, tmp_path):
        drained = ImportQueue(
            queue_id="old",
            user_id="u1",
            tmpdir=tmp_path,
            operation_id="queue-op-old",
            entries=[
                QueueEntry(
                    filename="a.json",
                    position=0,
                    path=tmp_path / "000.json",
                    status="complete",
                )
            ],
        )
        import_queue._queues["u1"] = drained

        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            replacement = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
            )
            await _yield_loop()
            assert import_queue.get_queue("u1") is replacement
            launcher.terminals[0]("complete", None)
            await _yield_loop()


class TestAnyQueueUndrained:
    """The busy gate's in-process half: queued files have no run row yet."""

    def _queue_with_status(
        self, tmp_path: Path, status: QueueEntryStatus
    ) -> ImportQueue:
        return ImportQueue(
            queue_id="q1",
            user_id="u1",
            tmpdir=tmp_path,
            operation_id="queue-op",
            entries=[
                QueueEntry(
                    filename="a.json",
                    position=0,
                    path=tmp_path / "000.json",
                    status=status,
                )
            ],
        )

    def test_empty_registry_is_not_busy(self):
        assert any_queue_undrained() is False

    def test_queued_not_started_entry_is_busy(self, tmp_path):
        # The critical case: no operation_runs row exists for this entry, so
        # only this in-process check can stop a deploy landing mid-queue.
        import_queue._queues["u1"] = self._queue_with_status(tmp_path, "queued")
        assert any_queue_undrained() is True

    def test_drained_queue_is_not_busy(self, tmp_path):
        import_queue._queues["u1"] = self._queue_with_status(tmp_path, "complete")
        assert any_queue_undrained() is False


class TestStreamingUploadCounter:
    """The busy gate's third signal: a POST mid-stream has neither a
    registered queue nor a run row, so only this counter can report it."""

    def test_probe_signal_is_busy_while_the_context_manager_is_held(self):
        assert uploads_streaming() == 0
        with streaming_upload():
            assert uploads_streaming() == 1
        assert uploads_streaming() == 0

    def test_concurrent_uploads_stack(self):
        with streaming_upload(), streaming_upload():
            assert uploads_streaming() == 2
        assert uploads_streaming() == 0

    def test_a_failing_upload_still_decrements(self):
        # The 413/422/429 paths all raise out of the streaming phase; a stuck
        # counter would report busy forever and block every future deploy.
        with pytest.raises(RuntimeError), streaming_upload():
            raise RuntimeError("stream blew up")
        assert uploads_streaming() == 0


class TestCancelPending:
    async def test_cancels_and_unlinks_only_unstarted_entries(self, tmp_path):
        entries = _entries(tmp_path, 3)
        entries[0].status = "running"
        import_queue._queues["u1"] = ImportQueue(
            queue_id="q",
            user_id="u1",
            tmpdir=tmp_path,
            operation_id="queue-op",
            entries=entries,
        )

        queue = cancel_pending("u1")

        assert queue is not None
        assert [e.status for e in queue.entries] == [
            "running",
            "cancelled",
            "cancelled",
        ]
        assert entries[0].path.exists()
        assert not entries[1].path.exists()
        assert not entries[2].path.exists()

    def test_no_queue_returns_none(self):
        assert cancel_pending("nobody") is None


class TestCleanupOrphanedQueueDirs:
    def test_removes_only_prefix_dirs(self, tmp_path, monkeypatch):
        monkeypatch.setattr(import_queue.tempfile, "gettempdir", lambda: str(tmp_path))
        orphan = tmp_path / f"{IMPORT_QUEUE_TMPDIR_PREFIX}abc123"
        orphan.mkdir()
        (orphan / "000.json").write_bytes(b"[]")
        unrelated = tmp_path / "unrelated-dir"
        unrelated.mkdir()
        prefix_file = tmp_path / f"{IMPORT_QUEUE_TMPDIR_PREFIX}not-a-dir"
        prefix_file.write_bytes(b"")

        cleanup_orphaned_queue_dirs()

        assert not orphan.exists()
        assert unrelated.exists()
        # Only directories are swept — a prefix-named file is not ours to touch.
        assert prefix_file.exists()

    def test_registered_queue_dir_survives_the_sweep(self, tmp_path, monkeypatch):
        # Belt-and-braces behind the lifespan ordering (the sweep is awaited
        # before the app serves, so no queue can exist yet): if a caller ever
        # runs the sweep beside live traffic again, a registered queue's dir
        # must still survive — rmtree'ing it would destroy the queue's files.
        monkeypatch.setattr(import_queue.tempfile, "gettempdir", lambda: str(tmp_path))
        live = tmp_path / f"{IMPORT_QUEUE_TMPDIR_PREFIX}live"
        live.mkdir()
        (live / "000.json").write_bytes(b"[]")
        orphan = tmp_path / f"{IMPORT_QUEUE_TMPDIR_PREFIX}orphan"
        orphan.mkdir()
        import_queue._queues["u1"] = ImportQueue(
            queue_id="q1",
            user_id="u1",
            tmpdir=live,
            operation_id="queue-op",
            entries=[QueueEntry(filename="a.json", position=0, path=live / "000.json")],
        )

        cleanup_orphaned_queue_dirs()

        assert live.exists()
        assert (live / "000.json").exists()
        assert not orphan.exists()


class TestDrainAsOneOperation:
    """The whole export is one operation, so a watcher attaches once.

    Per-file streams come and go as the drain advances; a client keyed to them
    is between streams every time a file changes, which is a blank view at
    exactly the moment someone checks back.
    """

    async def test_the_drain_is_streamable_before_the_first_file_starts(self, tmp_path):
        # The POST hands back this id, so a client that attaches immediately
        # must not race the background task into a 404.
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 2)
            )
            registry = sse_operations.get_operation_registry()
            assert await registry.get_stream(queue.operation_id) is not None

            await _yield_loop()
            launcher.terminals[0]("complete", None)
            await _yield_loop()
            launcher.terminals[1]("complete", None)
            await _yield_loop()

    async def test_every_file_is_parented_to_the_drain(self, tmp_path):
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 2)
            )
            await _yield_loop()
            launcher.terminals[0]("complete", None)
            await _yield_loop()
            launcher.terminals[1]("complete", None)
            await _yield_loop()

        parents = [call["parent_operation_id"] for call in launcher.calls]
        assert parents == [queue.operation_id, queue.operation_id]


class TestDrainTerminalPushIsBestEffort:
    """The drain's terminal push runs from the ``finally`` that still owes the
    export its coordinator completion and SSE teardown. A rejected payload must
    be logged there, not raised — raising would leave the export's stream open
    with no verdict on it."""

    async def test_rejected_payload_still_tears_the_drain_down(self, tmp_path):
        launcher = _CapturedLaunch()
        with (
            patch.object(import_queue, "launch_sse_operation", launcher),
            patch.object(
                sse_operations,
                "build_terminal_event",
                side_effect=ValueError("not_a_field"),
            ),
            patch.object(
                import_queue, "safe_complete_operation", new=AsyncMock()
            ) as completed,
            patch.object(
                import_queue, "finalize_sse_operation", new=AsyncMock()
            ) as finalized,
            structlog.testing.capture_logs() as logs,
        ):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
            )
            await _yield_loop()
            launcher.terminals[0]("complete", None)
            await _yield_loop()

            assert completed.await_count == 1
            assert finalized.await_count == 1

        assert queue.entries[0].status == "complete"
        assert (
            import_queue._queue_slot_token(queue.queue_id)
            not in sse_operations._active_operations
        )
        assert any(
            entry["log_level"] == "error"
            and entry["event"] == "Failed to push terminal SSE event"
            and entry["queue_id"] == queue.queue_id
            for entry in logs
        )


class TestQueuePositionReporting:
    """Overall position is counted in FILES, and only on terminal transitions.

    Blending it with the running file's own percentage is what makes a batch bar
    rewind when one file finishes and the next starts from zero. Counting
    settled entries makes it monotonic by construction, which is the property
    that lets someone trust it at a glance after twenty minutes away.
    """

    @staticmethod
    def _recording_broker() -> tuple[AsyncMock, list]:
        events: list = []
        broker = AsyncMock()

        async def _emit(event: object) -> None:
            events.append(event)

        broker.emit_progress = _emit
        return broker, events

    async def test_position_is_monotonic_and_counts_settled_files(self, tmp_path):
        broker, events = self._recording_broker()
        launcher = _CapturedLaunch()
        with (
            patch.object(import_queue, "launch_sse_operation", launcher),
            patch.object(import_queue, "get_progress_broker", return_value=broker),
        ):
            await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 3)
            )
            await _yield_loop()
            # A failed file still moves the export forward — it is settled.
            launcher.terminals[0]("error", {"error_message": "malformed"})
            await _yield_loop()
            launcher.terminals[1]("complete", None)
            await _yield_loop()
            launcher.terminals[2]("complete", None)
            await _yield_loop()

        currents = [event.current for event in events]
        assert currents == sorted(currents)
        assert currents[0] == 0
        assert currents[-1] == 3
        assert {event.total for event in events} == {3}

    async def test_the_running_file_is_named_in_the_message(self, tmp_path):
        broker, events = self._recording_broker()
        launcher = _CapturedLaunch()
        with (
            patch.object(import_queue, "launch_sse_operation", launcher),
            patch.object(import_queue, "get_progress_broker", return_value=broker),
        ):
            await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 2)
            )
            await _yield_loop()
            launcher.terminals[0]("complete", None)
            await _yield_loop()
            launcher.terminals[1]("complete", None)
            await _yield_loop()

        assert events[0].message == "File 1 of 2 — file-0.json"
        assert events[1].message == "File 2 of 2 — file-1.json"
        assert events[-1].message == "Imported 2 of 2 files"

    async def test_a_broker_failure_never_stops_the_drain(self, tmp_path):
        broker = AsyncMock()
        broker.emit_progress.side_effect = RuntimeError("tracking is down")
        launcher = _CapturedLaunch()
        with (
            patch.object(import_queue, "launch_sse_operation", launcher),
            patch.object(import_queue, "get_progress_broker", return_value=broker),
        ):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 2)
            )
            await _yield_loop()
            launcher.terminals[0]("complete", None)
            await _yield_loop()
            launcher.terminals[1]("complete", None)
            await _yield_loop()

        assert [e.status for e in queue.entries] == ["complete", "complete"]


class TestSettledEntryRecord:
    """A finished file keeps its numbers on the queue.

    They arrive on that file's own stream, which closes moments later — so
    without this, someone reloading an hour into a thirteen-file export sees
    thirteen status words and none of the counts they are actually after.
    """

    async def test_terminal_counts_and_timestamps_land_on_the_entry(self, tmp_path):
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
            )
            await _yield_loop()
            entry = queue.entries[0]
            assert entry.started_at is not None
            assert entry.settled_at is None

            launcher.terminals[0]("partial", {"track_plays": 14208, "errors": 3})
            await _yield_loop()

        assert entry.counts == {"track_plays": 14208, "errors": 3}
        assert entry.settled_at is not None
        assert entry.settled_at >= entry.started_at

    async def test_a_cancelled_entry_is_stamped_too(self, tmp_path):
        entries = _entries(tmp_path, 2)
        entries[0].status = "running"
        import_queue._queues["u1"] = ImportQueue(
            queue_id="q",
            user_id="u1",
            tmpdir=tmp_path,
            operation_id="queue-op",
            entries=entries,
        )

        queue = cancel_pending("u1")

        assert queue is not None
        assert queue.entries[1].settled_at is not None
        # The running one is untouched — it settles on its own terms.
        assert queue.entries[0].settled_at is None


class TestDrainCleanupSurvivesCancellation:
    """Shutdown must not cost a concurrency slot or leave bytes on disk.

    The drain's ``finally`` runs with the cancellation still pending, so it is
    re-delivered at the first ``await`` in the block — anything sequenced after
    one may never run. The slot is the expensive one: nothing reaps
    ``_active_operations``, so a leaked token costs a third of the cap until the
    process restarts.
    """

    async def test_a_cancelled_drain_releases_its_slot_and_sweeps_its_dir(
        self, tmp_path
    ):
        from src.interface.api.services.background import _background_tasks

        tmpdir = tmp_path / "queue-dir"
        tmpdir.mkdir()
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmpdir, entries=_entries(tmpdir, 2)
            )
            await _yield_loop()
            token = import_queue._queue_slot_token(queue.queue_id)
            assert token in sse_operations._active_operations

            drain = next(
                task
                for task in _background_tasks
                if task.get_name() == f"import_queue_{queue.queue_id}"
            )
            drain.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await drain

        assert drain.cancelled()
        assert sse_operations._active_operations == set()
        assert not tmpdir.exists()

    async def test_a_cancelled_drain_does_not_sit_out_the_sse_read_window(
        self, tmp_path
    ):
        # The window exists for a live client; there is none during a shutdown,
        # and the whole drain shares one budget with every other task.
        from src.interface.api.services.background import _background_tasks

        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            queue = await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
            )
            await _yield_loop()
            drain = next(
                task
                for task in _background_tasks
                if task.get_name() == f"import_queue_{queue.queue_id}"
            )
            drain.cancel()
            started = time.monotonic()
            with contextlib.suppress(asyncio.CancelledError):
                await drain

        assert time.monotonic() - started < 1.0


class TestRefusedStartLeavesNothingBehind:
    async def test_a_429_registers_no_stream(self, tmp_path):
        # The registry has no sweeper: an operation registered before a refused
        # claim would sit there, unreadable and unclosed, for the process's life.
        registry = sse_operations.get_operation_registry()
        before = set(registry._streams)
        for taken in range(sse_operations.SSEConstants.MAX_CONCURRENT_OPERATIONS):
            sse_operations._active_operations.add(f"other-{taken}")

        with pytest.raises(HTTPException):
            await start_queue(
                user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
            )

        assert set(registry._streams) == before

    async def test_the_active_check_and_the_claim_are_one_atomic_step(self, tmp_path):
        # Two POSTs land in the same loop turn — the caller has already awaited
        # its way through streaming megabytes, so this is a real race. An await
        # between the check and the registry insert would let both through, and
        # the loser's drain would run untracked: holding a slot and a temp dir
        # nothing can see, cancel, or sweep.
        launcher = _CapturedLaunch()
        with patch.object(import_queue, "launch_sse_operation", launcher):
            first, second = await asyncio.gather(
                start_queue(
                    user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
                ),
                start_queue(
                    user_id="u1", tmpdir=tmp_path, entries=_entries(tmp_path, 1)
                ),
                return_exceptions=True,
            )
            outcomes = [first, second]
            started = [q for q in outcomes if isinstance(q, ImportQueue)]
            refused = [e for e in outcomes if isinstance(e, HTTPException)]
            assert len(started) == 1
            assert len(refused) == 1
            assert refused[0].status_code == 409
            assert import_queue.get_queue("u1") is started[0]

            await _yield_loop()
            for terminal in launcher.terminals:
                terminal("complete", None)
            await _yield_loop()
