"""Schedule repository protocol.

Split from the former monolithic ``interfaces.py``.
"""

from collections.abc import Awaitable
from datetime import datetime
from typing import Protocol
from uuid import UUID

from src.domain.entities.schedule import Schedule


class ScheduleRepositoryProtocol(Protocol):
    """Repository interface for ``Schedule`` persistence (v0.8.2 scheduling).

    Two access patterns: per-user **CRUD** (the ``schedules`` table has no RLS,
    so every CRUD method filters by ``user_id``) and the cross-tenant **system
    hot-path** the scheduler polls (``find_due_schedules`` / ``mark_schedule_*``
    / ``list_stuck_started`` take no ``user_id`` by design). The optimistic
    claim in ``mark_schedule_started`` is what makes concurrent polling safe.
    """

    def create(self, schedule: Schedule) -> Awaitable[Schedule]:
        """Insert a new schedule. Maps a one-per-target unique violation to
        ``ScheduleAlreadyExistsError``.
        """
        ...

    def update_schedule(
        self, schedule: Schedule, *, user_id: str
    ) -> Awaitable[Schedule]:
        """Overwrite the mutable fields of an existing schedule (user-scoped).

        Raises ``NotFoundError`` if no row matches ``(id, user_id)``.
        """
        ...

    def delete_for_user(self, schedule_id: UUID, *, user_id: str) -> Awaitable[bool]:
        """Delete one schedule. Returns ``True`` if a row was removed."""
        ...

    def get_by_id_for_user(
        self, schedule_id: UUID, *, user_id: str
    ) -> Awaitable[Schedule | None]:
        """Return the schedule if it exists AND is owned by ``user_id``."""
        ...

    def get_for_target(
        self,
        *,
        user_id: str,
        workflow_id: UUID | None = None,
        sync_target: str | None = None,
    ) -> Awaitable[Schedule | None]:
        """Return this user's schedule for one target (exactly one arg), or None."""
        ...

    def list_for_user(self, *, user_id: str) -> Awaitable[list[Schedule]]:
        """List all of a user's schedules, newest-first."""
        ...

    def set_poll_interval(
        self, *, user_id: str, sync_target: str, interval_minutes: int
    ) -> Awaitable[None]:
        """Put one sync schedule on this interval, whatever cadence it had.

        No-op if it has no row.

        Deliberately narrow rather than a general ``update_schedule`` call: an
        adaptive poller rewriting its own cadence must not also rewrite the
        user-owned fields that method carries (``status``, ``timezone``,
        ``next_run_at``), or a backoff tick would silently undo a user's edit.

        This is the mechanism that makes backoff a *cost* mechanism and not only a
        politeness one: the scheduler wakes on ``next_run_at``, which is derived
        from this interval, so a stretched interval lets an idle database stay
        suspended instead of waking on a fixed tick to decide it has nothing to do.
        """
        ...

    def set_next_run_at(
        self, *, user_id: str, sync_target: str, next_run_at: datetime
    ) -> Awaitable[None]:
        """Push one sync schedule's next fire time out. No-op if it has no row.

        Only the demand path needs this. A scheduled run already recomputes
        ``next_run_at`` when it releases its claim; a demand-triggered poll has no
        such release, so without this the heartbeat would fire moments after a
        poll that had just succeeded.
        """
        ...

    def try_acquire_poll_lock(self, key: int = ...) -> Awaitable[bool]:
        """Try to win this tick's transaction-level poll lock. ``True`` iff held.

        Taken at the top of the poll transaction so only one replica scans per tick;
        auto-releases when that transaction ends. Not a correctness mechanism — the
        atomic ``mark_schedule_started`` claim prevents double-dispatch.
        """
        ...

    def find_due_schedules(
        self, now: datetime, *, limit: int = ...
    ) -> Awaitable[list[Schedule]]:
        """Enabled, unclaimed schedules whose fire time has arrived (all users)."""
        ...

    def find_next_wake_at(
        self, *, stuck_timeout_seconds: int
    ) -> Awaitable[datetime | None]:
        """Earliest instant the scheduler must next act, or ``None`` if never.

        The earlier of the next due fire time and the next stuck-claim reap
        deadline — both, because a claimed-but-abandoned row is excluded from the
        due query and would otherwise never be reaped. Lets the loop sleep to
        that instant instead of polling on a fixed cadence, which is both cheaper
        (an idle database can suspend in between) and more punctual (a fixed poll
        fires up to one interval late).
        """
        ...

    def get_by_id(self, id_: UUID) -> Awaitable[Schedule]:
        """Return a schedule by id, cross-tenant (no ``user_id`` filter).

        System hot-path read: the scheduler re-reads a claimed row's current
        cadence before the terminal write. Raises ``NotFoundError`` if the row is
        gone. CRUD callers use the user-scoped ``get_by_id_for_user`` instead.
        """
        ...

    def mark_schedule_started(
        self,
        schedule_id: UUID,
        *,
        expected_next_run_at: datetime,
        now: datetime,
    ) -> Awaitable[bool]:
        """Optimistically claim a due schedule. ``True`` iff this caller won."""
        ...

    def mark_schedule_completed(
        self,
        schedule_id: UUID,
        *,
        next_run_at: datetime,
        last_run_at: datetime,
        last_run_status: str,
        last_run_id: UUID | None = None,
    ) -> Awaitable[bool]:
        """Record a successful fire, reset failures, advance, release the claim."""
        ...

    def mark_schedule_skipped(
        self,
        schedule_id: UUID,
        *,
        next_run_at: datetime,
        last_run_at: datetime,
        last_run_status: str,
        reset_failures: bool = False,
    ) -> Awaitable[bool]:
        """Release the claim and advance without counting a run (skip).

        ``reset_failures=True`` also clears the failure streak (used for
        ``skipped_already_running``, where the workflow is demonstrably healthy).
        """
        ...

    def mark_schedule_failed(
        self,
        schedule_id: UUID,
        *,
        next_run_at: datetime,
        last_run_at: datetime,
        last_error: str,
        last_run_status: str = "failed",
    ) -> Awaitable[bool]:
        """Record a failed fire, increment failures, advance, release the claim."""
        ...

    def mark_schedule_disabled(
        self, schedule_id: UUID, *, last_error: str
    ) -> Awaitable[bool]:
        """Disable a claimed schedule and release its claim (orphaned target)."""
        ...

    def list_stuck_started(
        self,
        timeout_seconds: int,
        *,
        now: datetime,
        limit: int = ...,
    ) -> Awaitable[list[Schedule]]:
        """Schedules claimed longer ago than ``timeout_seconds`` (all users)."""
        ...
