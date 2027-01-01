"""What can sync: one target for each capability to sync that a connector declares.

A target is named ``"<service>:<kind>"``. Nothing lists the targets: a connector
that declares ``history_import_api``, ``likes_import``, ``likes_export`` or
``playlist_import`` has the target ``<service>:plays``, ``<service>:likes``,
``<service>:likes_export`` or ``<service>:playlist_rules``. The schedules, the API,
the assistant, the CLI and the activity groups all read them from here, so a new
connector needs no edit outside its package.

The direction is part of the name, because one service can do both, and the two
directions keep their own checkpoint.

**Dispatchable is not the same as user-schedulable.** The adaptive play poller
owns its own cadence: it rewrites ``interval_minutes`` on its schedule row after
every poll so the scheduler sleeps through a backed-off interval instead of
waking to be told no. There is exactly one schedule row per (user, sync_target),
so a user editing that row through the generic daily/weekly picker would silently
convert it to a fixed cadence and switch the adaptivity off. A connector that
declares ``play_polling`` therefore has a plays target that
``validate_sync_target`` refuses, while the scheduler still runs it.
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import datetime, timedelta
from functools import cache
from typing import Final

from attrs import define

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases.apply_playlist_assignments import (
    apply_to_operation_result,
    run_apply_playlist_assignments,
)
from src.application.use_cases.export_likes import run_likes_export
from src.application.use_cases.import_likes import run_likes_import
from src.application.use_cases.import_play_history import run_import
from src.domain.entities.connector import (
    Capability,
    ConnectorDescriptor,
    ImportMode,
)
from src.domain.entities.operations import OperationResult, SyncKind
from src.domain.entities.progress import ProgressEmitter
from src.domain.repositories.play import PlayImportRequest
from src.domain.services.play_poll_decision import PollTrigger

# Re-exported from domain rather than redeclared: the value crosses this seam
# into apply_poll_result, so two copies could drift and accept a kind the
# other cannot represent, with no type error at the boundary.
type PollTriggerKind = PollTrigger


@define(frozen=True, slots=True)
class TriggerContext:
    """Which sync target is asked to run, why and when."""

    user_id: str
    service: str
    trigger: PollTriggerKind
    now: datetime
    # Demand callers may require a tighter freshness bound than the target's own
    # cadence would apply. None means "use the target's own judgement".
    max_age: timedelta | None = None


@define(frozen=True, slots=True)
class PollClaim:
    """A target's verdict on whether this trigger may proceed.

    ``payload`` is opaque to the runner and round-tripped untouched to the
    matching ``finish_poll``. The two hooks are always supplied together by the
    same target, so it can carry whatever that target needs (the pre-poll backoff
    state, the cap in force) without the descriptor knowing any target's shape.
    """

    granted: bool
    veto_reason: str | None = None
    payload: object = None


@define(frozen=True, slots=True)
class PollOutcome:
    """What the run produced, handed back to the target to fold into its state."""

    context: TriggerContext
    claim: PollClaim
    succeeded: bool
    result: object = None


type PollBeginHook = Callable[[TriggerContext], Awaitable[PollClaim]]
type PollFinishHook = Callable[[PollOutcome], Awaitable[None]]


@define(frozen=True, slots=True)
class SyncOptions:
    """What the one who starts a sync can ask for. A scheduled run asks nothing."""

    mode: ImportMode | None = None
    since: datetime | None = None
    until: datetime | None = None
    # Stop after so many items. An import of likes finishes its page. None moves all,
    # and 0 sends none: only an export of likes has other work to do then.
    limit: int | None = None
    # Start again instead of going on from the last run.
    force: bool = False
    # Somebody waits for the result: leave out what can wait for a later run. The
    # runner sets this, not a user, so no target refuses it.
    urgent: bool = False
    # The runner stops the sync after a longer time, so one that can go on in its
    # next run ends itself before. The runner sets this too.
    time_limit: timedelta | None = None

    def asked(self) -> frozenset[str]:
        """The names of the options that are set."""
        values = {
            "mode": self.mode,
            "since": self.since,
            "until": self.until,
            "limit": self.limit,
            "force": self.force,
        }
        return frozenset(
            name
            for name, value in values.items()
            if value is not None and value is not False
        )


type SyncRunner = Callable[
    [str, str, SyncOptions, ProgressEmitter | None], Awaitable[OperationResult]
]


async def _run_plays(
    user_id: str, service: str, options: SyncOptions, emitter: ProgressEmitter | None
) -> OperationResult:
    request = PlayImportRequest(
        mode=options.mode or "incremental",
        since=options.since,
        until=options.until,
        limit=options.limit,
        force=options.force,
        retry_older=not options.urgent,
    )
    return await run_import(user_id, service, request, progress_emitter=emitter)


async def _run_likes(
    user_id: str, service: str, options: SyncOptions, emitter: ProgressEmitter | None
) -> OperationResult:
    return await run_likes_import(
        user_id,
        connector=service,
        max_imports=options.limit,
        force=options.force,
        progress_emitter=emitter,
    )


async def _run_likes_export(
    user_id: str, service: str, options: SyncOptions, emitter: ProgressEmitter | None
) -> OperationResult:
    return await run_likes_export(
        user_id,
        connector=service,
        max_exports=options.limit,
        time_limit=options.time_limit,
        progress_emitter=emitter,
    )


async def _run_playlist_rules(
    user_id: str, service: str, options: SyncOptions, emitter: ProgressEmitter | None
) -> OperationResult:
    result = await run_apply_playlist_assignments(
        user_id,
        service=service,
        time_limit=options.time_limit,
        progress_emitter=emitter,
    )
    return apply_to_operation_result(result)


@define(frozen=True, slots=True)
class _Kind:
    """One kind of sync, for every service that declares its capability."""

    capability: Capability
    # Takes the service's display name.
    label: str
    run: SyncRunner
    # The names of the ``SyncOptions`` that it reads for every service. An import
    # of plays also reads those that the connector declares.
    options: frozenset[str]
    # The smallest ``SyncOptions.limit`` that leaves it something to do.
    least_limit: int = 1


_KINDS: Final[Mapping[SyncKind, _Kind]] = {
    "plays": _Kind(
        capability="history_import_api",
        label="{} plays",
        run=_run_plays,
        options=frozenset({"mode"}),
    ),
    "likes": _Kind(
        capability="likes_import",
        label="{} likes",
        run=_run_likes,
        options=frozenset({"limit", "force"}),
    ),
    "likes_export": _Kind(
        capability="likes_export",
        label="Likes to {}",
        run=_run_likes_export,
        options=frozenset({"limit"}),
        # It takes likes back, whatever the limit.
        least_limit=0,
    ),
    "playlist_rules": _Kind(
        capability="playlist_import",
        label="{} playlist rules",
        run=_run_playlist_rules,
        options=frozenset(),
    ),
}


@define(frozen=True, slots=True, kw_only=True)
class SyncTargetSpec:
    """Everything the runner and the interfaces need to know about one target."""

    service: str
    kind: SyncKind
    # Human-readable name — the single source of display labels, consumed by the
    # API list read-model and the CLI schedule table.
    label: str
    runner: SyncRunner
    # What the user's sign-in has to allow. The trigger route's 409 gate and the
    # list endpoint's availability flag both read it, so a target can never
    # advertise itself as runnable and then be refused.
    capability: Capability
    options: frozenset[str]
    least_limit: int = 1
    # The modes that ``SyncOptions.mode`` can name, the default of a run by hand first.
    modes: tuple[ImportMode, ...] = ()
    # What the user should know about this service before they sync.
    note: str | None = None
    # False for targets whose cadence is managed for the user (see module docs).
    user_schedulable: bool = True
    # Supplied as a pair, or not at all. A target with no hooks always runs.
    try_begin_poll: PollBeginHook | None = None
    finish_poll: PollFinishHook | None = None

    def check(self, options: SyncOptions) -> None:
        """Refuse an option that this target would not act on.

        Raises:
            ValueError: If the target doesn't take an option, the limit or the mode.
        """
        if unused := sorted(options.asked() - self.options):
            raise ValueError(f"{self.label} takes no {', '.join(unused)}")
        if options.limit is not None and options.limit < self.least_limit:
            raise ValueError(f"{self.label} takes no limit below {self.least_limit}")
        if options.mode is not None and options.mode not in self.modes:
            raise ValueError(
                f"{self.label} takes no mode {options.mode!r}; it takes: "
                f"{', '.join(self.modes)}"
            )

    async def run(
        self,
        user_id: str,
        options: SyncOptions | None = None,
        emitter: ProgressEmitter | None = None,
    ) -> OperationResult:
        """Do the work of this target for one user.

        Raises:
            ValueError: If the target doesn't take one of the options.
        """
        options = options or SyncOptions()
        self.check(options)
        return await self.runner(user_id, self.service, options, emitter)


def _play_poll_hooks() -> tuple[PollBeginHook, PollFinishHook]:
    """Resolve the play-poll hooks lazily.

    Function-scoped so this module stays importable from the interface layer
    without dragging in the policy's repository and token-storage dependencies —
    the same narrow-edge shape used for the metric-config provider.
    """
    from src.application.services import play_poll_policy

    return play_poll_policy.try_begin_poll, play_poll_policy.finish_poll


async def _begin_play_poll(context: TriggerContext) -> PollClaim:
    begin, _ = _play_poll_hooks()
    return await begin(context)


async def _finish_play_poll(outcome: PollOutcome) -> None:
    _, finish = _play_poll_hooks()
    await finish(outcome)


def sync_target_name(service: str, kind: SyncKind) -> str:
    """The name of the target that does this kind of sync for a service."""
    return f"{service}:{kind}"


def derive_sync_targets(
    descriptors: Iterable[ConnectorDescriptor],
) -> dict[str, SyncTargetSpec]:
    """The targets of these connectors, by name."""
    targets: dict[str, SyncTargetSpec] = {}
    for connector in descriptors:
        for kind, work in _KINDS.items():
            if work.capability not in connector.capabilities:
                continue
            polled = kind == "plays" and connector.play_polling is not None
            targets[sync_target_name(connector.name, kind)] = SyncTargetSpec(
                service=connector.name,
                kind=kind,
                label=work.label.format(connector.display_name),
                runner=work.run,
                capability=work.capability,
                options=work.options | connector.import_options
                if kind == "plays"
                else work.options,
                least_limit=work.least_limit,
                # A file is uploaded, so it is never a sync.
                modes=tuple(m for m in connector.import_modes if m != "file")
                if kind == "plays"
                else (),
                note=connector.capability_notes.get(work.capability),
                user_schedulable=not polled,
                try_begin_poll=_begin_play_poll if polled else None,
                finish_poll=_finish_play_poll if polled else None,
            )
    return dict(sorted(targets.items()))


@cache
def sync_targets() -> Mapping[str, SyncTargetSpec]:
    """The targets of the registered connectors, by name."""
    return derive_sync_targets(default_connector_catalog().list_descriptors())


def user_schedulable_targets() -> tuple[str, ...]:
    """The targets a user, the assistant or the API may attach a schedule to."""
    return tuple(t for t, spec in sync_targets().items() if spec.user_schedulable)


def sync_operation_type(target: str) -> str:
    """The name that every run of a target has in the log, whoever started it."""
    return f"sync:{target}"


def sync_target_label(target: str) -> str:
    """Friendly name for a sync target, falling back to the raw id if unknown.

    Reads the full map, not just the schedulable subset: the play poller's
    schedule row is real and appears in listings, so it needs a real label.
    """
    spec = sync_targets().get(target)
    return spec.label if spec else target


def require_sync_target(raw: str) -> SyncTargetSpec:
    """The target of this name.

    Raises:
        ValueError: If no connector has it.
    """
    spec = sync_targets().get(raw)
    if spec is None:
        raise ValueError(
            f"unknown sync target {raw!r}; valid targets: {', '.join(sync_targets())}"
        )
    return spec


def validate_sync_target(raw: str) -> str:
    """Return the sync target if a user may schedule it, else raise ``ValueError``.

    Deliberately narrower than ``sync_targets()``: a self-managed target is
    dispatchable but must not be reachable from the generic cadence surfaces,
    which would overwrite its adaptive interval with a fixed one.
    """
    if raw not in user_schedulable_targets():
        valid = ", ".join(user_schedulable_targets())
        raise ValueError(f"unknown sync target {raw!r}; valid targets: {valid}")
    return raw
