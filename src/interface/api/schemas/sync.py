"""Pydantic v2 schemas for the sync targets and the runs that a user starts."""

from collections.abc import Mapping
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, Field
from pydantic.config import JsonDict, JsonValue

from src.application.use_cases._shared.sync_targets import SyncOptions, sync_targets
from src.domain.entities.connector import Connection, ConnectionState, ImportMode
from src.domain.entities.operations import SyncKind


def _list_sync_targets(schema: JsonDict) -> None:
    """Make the registry's targets the enum of a target in the API schema."""
    schema["enum"] = list[JsonValue](sync_targets())


SyncTargetId = Annotated[str, Field(json_schema_extra=_list_sync_targets)]


class SyncTargetSchema(BaseModel):
    """One sync target: what it moves, how it can run, and whether it can run now.

    ``connection`` is per user and comes from the same rule that the run route
    refuses with a 409: a target runs when it is ``usable``.
    """

    id: SyncTargetId
    label: str
    # Registry key of the connector to connect when the target is blocked.
    service: str
    kind: SyncKind
    # The modes a run by hand can ask for, the default first. Empty where the
    # target has no choice.
    modes: list[ImportMode]
    # What the user should know about this service before they sync.
    note: str | None
    # True for targets whose cadence the server manages (the adaptive play
    # poller — see the sync_targets module docstring). The web renders these
    # with a read-only cadence line and a toggle, not the daily/weekly picker.
    self_managed: bool
    connection: ConnectionState


class SyncTargetListResponse(BaseModel):
    data: list[SyncTargetSchema]

    @classmethod
    def from_registry(cls, access: Mapping[str, Connection]) -> Self:
        """Project the targets into wire rows for one user."""
        return cls(
            data=[
                SyncTargetSchema(
                    id=target,
                    label=spec.label,
                    service=spec.service,
                    kind=spec.kind,
                    modes=list(spec.modes) if len(spec.modes) > 1 else [],
                    note=spec.note,
                    self_managed=not spec.user_schedulable,
                    connection=access[target].state,
                )
                for target, spec in sync_targets().items()
            ]
        )


class SyncRunRequest(BaseModel):
    """What to ask of one run. An option that the target doesn't take is a 400."""

    mode: ImportMode | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    # Stop after so many items. An import of likes finishes its page. An export of
    # likes that sends 0 only takes likes back.
    limit: int | None = Field(default=None, ge=0)
    # Start again instead of going on from the last run.
    force: bool = False

    def to_options(self) -> SyncOptions:
        """The same request in the application's terms."""
        return SyncOptions(
            mode=self.mode,
            since=self.since,
            until=self.until,
            limit=self.limit,
            force=self.force,
        )
