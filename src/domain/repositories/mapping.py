"""Value types shared by every typed mapping table (v0.12.0.2).

Tracks, artists and albums each keep a mapping table — "this connector row is
this canonical entity" — and each needs the same assert and the same primary
election over it. The shapes here are what both are spoken in, named by role
rather than by entity so one repository can serve all three: ``owner_id`` is the
canonical entity (a track, an artist, an album), ``connector_id`` the
connector row's database id.
"""

from collections.abc import Mapping
from typing import Literal, NamedTuple
from uuid import UUID

from attrs import define, field

from src.domain.entities.shared import JsonDict
from src.domain.entities.track_mapping import SupersessionReason

# How an election treats a pair that already holds a live primary.
#
# ``fill`` promotes into a vacancy only — a pair whose slot is held, whether by
# a user pin or an automatic choice, is left exactly as it is. ``reset`` deposes
# the pair's live primaries first and then elects the named mapping, which is
# what "make *this* one the primary" means for a caller that has just decided
# it. Every election is one of these two; the vacancy guard is the same UPDATE
# either way, and ``reset`` only makes it vacuously true.
type ElectionMode = Literal["fill", "reset"]


class PrimaryCandidate(NamedTuple):
    """A (canonical, connector, connector row) triple to elect primary."""

    owner_id: UUID
    connector_name: str
    connector_id: UUID


@define(frozen=True, slots=True)
class PrimaryVacancyRepair:
    """One (canonical, connector) pair whose vacant primary slot was filled.

    Returned by the bulk repair so the caller can report what moved — and, in
    dry-run, what would move — without a second query.
    """

    owner_id: UUID
    connector_name: str
    connector_id: UUID
    mapping_id: UUID
    confidence: int


@define(frozen=True, slots=True)
class AssertedMappingRow:
    """One row ``assert_mappings`` actually wrote this batch — new or successor.

    Populated in the assert straight from the repository's own normalised
    insert rows, never re-read from the database. ``record_assertion`` groups
    over these to emit events instead of re-querying: within one transaction,
    the row this session just wrote already *is* what a same-transaction
    SELECT would return.
    """

    id: UUID
    user_id: str
    owner_id: UUID
    connector_id: UUID
    connector_name: str
    confidence: int
    origin: str
    confidence_evidence: JsonDict | None


@define(frozen=True, slots=True)
class MappingAssertion:
    """Outcome of one ``assert_mappings`` batch.

    ``superseded`` maps each retired mapping to the successor that replaced it
    — the edges a resolution event needs.

    ``held`` names the connector rows a claimant was refused on a table whose
    first claimant keeps the key, each with the owner that holds it. The
    refused claimants are the batch's rows on that connector row whose owner
    is not the holder; the holder's own row in the same batch is a touch.
    A batch on such a table must belong to one user, because connector rows
    are shared across users and each user has a holder of their own.

    ``primacy_restorations`` names the pairs whose retired incumbent
    had been primary, for the caller to re-elect on the successor's
    owner. ``vacated_owners`` names the (owner, connector) pairs a changed
    decision left without a primary because the successor landed on a
    *different* owner; the restoration above only re-promotes on the new one,
    and the departed owner needs its own heal (a surviving sibling promoted)
    — the FM4d drift migration 044's pre-pass had to repair on 366 production
    rows.

    ``written`` carries the full row for every mapping that landed live this
    batch (``created`` plus ``superseded.values()``); it is what
    ``record_assertion`` sources its events from.
    ``reason`` is the reason stamped on every retired row this batch produced,
    so event emission agrees with the column.
    """

    created: tuple[UUID, ...] = ()
    touched: tuple[UUID, ...] = ()
    superseded: Mapping[UUID, UUID] = field(factory=dict[UUID, UUID])
    held: Mapping[UUID, UUID] = field(factory=dict[UUID, UUID])
    primacy_restorations: tuple[PrimaryCandidate, ...] = ()
    vacated_owners: tuple[tuple[UUID, str], ...] = ()
    written: tuple[AssertedMappingRow, ...] = ()
    reason: SupersessionReason = "rematch"
