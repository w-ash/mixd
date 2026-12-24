"""The connector-record seam shared by every typed entity.

A connector record is what one service says about one of its own entities — an
artist, an album. Each kind keeps its records in a global cache table and its
"this record is this canonical entity" mappings in a per-user table, and each
needs the same operations over the pair, so one protocol serves them all.
"""

from collections.abc import Awaitable, Mapping, Sequence
from typing import Protocol
from uuid import UUID

from attrs import define

from src.domain.repositories.mapping import MappingAssertion


@define(frozen=True, slots=True)
class MappedRecord[Record]:
    """One live mapping on a canonical entity, with the connector record it names."""

    match_method: str
    confidence: int
    is_primary: bool
    record: Record


class ConnectorRecordRepositoryProtocol[Record, Owner](Protocol):
    """A connector-record cache plus the mappings from its records to ``Owner``.

    The cache is global: every tenant reads the same record, so only the
    service that owns a payload may overwrite one.
    """

    def upsert_records(
        self, connector_name: str, records: Sequence[Record]
    ) -> Awaitable[dict[str, Record]]:
        """Store a service's own records, keyed by connector identifier.

        For a caller holding the connector's own payload. A renamed entity is
        a *touch* of its row, never a new one: the service identifier is the
        identity, so every other column is overwritten and the row id
        survives. A payload that omits an augmentable column leaves the stored
        value. A caller that only learned an identifier second-hand wants
        :meth:`ensure_records`.
        """
        ...

    def ensure_records(
        self, connector_name: str, records: Sequence[Record]
    ) -> Awaitable[dict[str, Record]]:
        """Insert the absent records, touch the present ones, return the stored rows.

        An existing row keeps every column it has set: ``last_updated`` moves,
        and a NULL column is filled only when the entity declares it
        augmentable. For a caller that inferred an identifier without the
        service's own payload — a track credit states an artist's id and name,
        nothing more.
        """
        ...

    def find_records(
        self, connector_name: str, identifiers: Sequence[str]
    ) -> Awaitable[dict[str, Record]]:
        """The stored records for a connector's identifiers, keyed by identifier.

        Absent identifiers are simply missing from the result.
        """
        ...

    def find_owners_by_record_ids(
        self, record_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, Owner]]:
        """Canonical entities reachable from record row ids through live mappings."""
        ...

    def get_full_mappings(
        self, owner_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[dict[UUID, list[MappedRecord[Record]]]]:
        """Every live mapping of each canonical entity with its record, primary first.

        An entity with no mapping has no key.
        """
        ...

    def touch_last_seen(
        self, connector_name: str, record_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[None]:
        """Stamp ``last_seen_at`` on the live mappings of re-encountered records.

        Re-encounter is freshness, not evidence: confidence and primacy are
        never touched here, and manual overrides are stamped too.
        """
        ...

    def claim_mappings(
        self, rows: Sequence[Mapping[str, object]]
    ) -> Awaitable[MappingAssertion]:
        """Map records to canonical entities; the first claimant keeps a record.

        A batch belongs to one user. A row whose record another owner already
        maps, in the table or earlier in the batch, is refused and reported in
        ``held``. A re-claim by the holder only stamps freshness. Each new
        mapping fills its owner's primary slot for the connector if that slot
        is vacant, and is recorded as a resolution event.
        """
        ...
