"""The enrichment loop: identify stored entities against MusicBrainz, in windows.

A run reads the entities due for a look, asks MusicBrainz about each one, and
writes what it learned one window at a time. An :class:`EnrichmentRecipe`
supplies what differs per entity: the queries, what counts as agreement, and
the rows a window writes.

No provider call is awaited between a window's first write and its commit. The
answers of a window are all held in memory, then written and committed
together, so the run locks no row while it waits on MusicBrainz. An
interruption loses only the current window, and those entities are still due on
the next run.

A name search never decides anything on its own. A hit counts only when the
recipe says it agrees exactly, and exactly one hit may agree. A tie leaves the
entity unidentified, and is counted.
"""

from collections.abc import Awaitable, Sequence
from datetime import datetime
from itertools import batched
from typing import ClassVar, Final, Protocol
from uuid import UUID

from attrs import define, field

from src.application.use_cases._shared.batch_commit import commit_batch
from src.config import create_evaluation_service, get_logger
from src.domain.entities.operations import (
    RESOLUTION_FAILURES_KEY,
    RESOLUTION_FAILURES_TRUNCATED_KEY,
    OperationResult,
)
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.entities.resolution_event import EntityKind
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.entities.track_mapping import MatchMethod
from src.domain.repositories.connector_record import (
    ConnectorRecordRepositoryProtocol,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

MUSICBRAINZ: Final = "musicbrainz"

# Entities per commit. Small because each one costs a second of wall clock at
# MusicBrainz' rate limit: a wider window buys nothing and loses more work to
# an interruption.
_WINDOW_SIZE: Final = 25

# Candidates one run will look at when the caller names no limit. At 1 req/s
# this is roughly eight minutes of MusicBrainz budget.
_DEFAULT_LIMIT: Final = 500

# Per-entity failures kept in the result. The audit row's ``issues`` is a
# JSONB column, not a log — the rest are counted and left to the logs.
_MAX_ISSUES: Final = 50


class CanonicalEntity(Protocol):
    """A canonical entity a run identifies."""

    @property
    def id(self) -> UUID: ...


class MusicBrainzRecord(Protocol):
    """One MusicBrainz statement about an entity."""

    @property
    def mbid(self) -> str: ...


class MatchEvidence(Protocol):
    """What an identification rests on."""

    @property
    def final_score(self) -> int: ...

    def as_dict(self) -> dict[str, object]: ...


@define(frozen=True, slots=True)
class Identified[Entity, Lookup]:
    """One entity, the MusicBrainz statement about it, and why they match."""

    entity: Entity
    lookup: Lookup
    evidence: MatchEvidence


@define(frozen=True, slots=True)
class MappingClaim[Entity: CanonicalEntity]:
    """One connector record this run asks to map to one canonical entity."""

    entity: Entity
    service: str
    identifier: str
    record_id: UUID
    match_method: MatchMethod
    evidence: MatchEvidence


class EnrichmentRecipe[
    Entity: CanonicalEntity,
    Lookup: MusicBrainzRecord,
    Record,
](Protocol):
    """What the loop needs to know about one kind of entity."""

    kind: ClassVar[EntityKind]

    @property
    def connectors(self) -> ConnectorRecordRepositoryProtocol[Record, Entity]:
        """The entity's connector records, and the mappings to claim them on."""
        ...

    def candidates(
        self, *, user_id: str, older_than: datetime, limit: int
    ) -> Awaitable[Sequence[Entity]]:
        """The entities due for a look, least recently touched first."""
        ...

    def label(self, entity: Entity) -> str:
        """The name a person knows the entity by."""
        ...

    def mbid_of(self, entity: Entity) -> str | None:
        """The MusicBrainz id the entity already carries."""
        ...

    def search(self, entity: Entity) -> Awaitable[Sequence[Lookup]]:
        """The search hits for an entity that carries no MusicBrainz id."""
        ...

    def lookup(self, mbid: str) -> Awaitable[Lookup | None]:
        """The full record for one MusicBrainz id, relations included."""
        ...

    def anchor_evidence(self) -> MatchEvidence:
        """The evidence for an entity read through the id it already carries."""
        ...

    def agree(self, entity: Entity, hit: Lookup) -> MatchEvidence | None:
        """The evidence when a hit's spelling is exactly the entity's, else None."""
        ...

    def complete(self, window: Sequence[Entity]) -> Awaitable[Sequence[str]]:
        """Read what else a window needs, from any provider, identified or not.

        Awaited once a window, after its last lookup and before any write. It
        holds what it read for :meth:`write`, and returns the faults to report.
        """
        ...

    def preview(self, identified: Sequence[Identified[Entity, Lookup]]) -> int:
        """Count what :meth:`write` would do. Returns the mappings it would claim."""
        ...

    def write(
        self,
        identified: Sequence[Identified[Entity, Lookup]],
        unresolved: Sequence[UUID],
        *,
        user_id: str,
    ) -> Awaitable[Sequence[MappingClaim[Entity]]]:
        """Write what a window learned and return the mappings to claim.

        One statement per table (one per service for connector records), the
        global tables first and in the same order on every run, so that two
        users' runs cannot deadlock. It makes no provider call, and it moves
        every entity's ``updated_at``: that sends the ``unresolved`` ones, which
        MusicBrainz did not identify, to the back of the queue too.
        """
        ...


@define(slots=True)
class _Tally:
    """Counters and per-entity failures accumulated across the run."""

    processed: int = 0
    identified: int = 0
    mappings: int = 0
    unresolved: int = 0
    ambiguous: int = 0
    shared_mbid: int = 0
    issues: list[JsonDict] = field(factory=list)


async def run_enrichment[
    Entity: CanonicalEntity,
    Lookup: MusicBrainzRecord,
    Record,
](
    recipe: EnrichmentRecipe[Entity, Lookup, Record],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    limit: int | None,
    older_than: datetime,
    dry_run: bool,
    progress_emitter: ProgressEmitter | None,
) -> OperationResult:
    """Run one enrichment pass over the entities due for it.

    The caller has entered ``uow``; this commits it after the candidate read
    and once per window. A dry run makes the same lookups and writes nothing.
    """
    candidates = await recipe.candidates(
        user_id=user_id, older_than=older_than, limit=limit or _DEFAULT_LIMIT
    )
    # Ends the read's transaction, so no connection sits idle in one while the
    # first window, or a whole dry run, waits on MusicBrainz.
    await commit_batch(uow)
    run = _Run(recipe, uow, user_id=user_id, dry_run=dry_run)
    await run.execute(candidates, progress_emitter or NullProgressEmitter())

    logger.info(
        "Enrichment complete",
        kind=recipe.kind,
        user_id=user_id,
        dry_run=dry_run,
        processed=run.tally.processed,
        identified=run.tally.identified,
        unresolved=run.tally.unresolved,
    )
    return _build_result(recipe.kind, run.tally, dry_run=dry_run)


@define(slots=True)
class _Run[Entity: CanonicalEntity, Lookup: MusicBrainzRecord, Record]:
    """One pass in progress: the recipe, and what it has counted so far."""

    recipe: EnrichmentRecipe[Entity, Lookup, Record]
    uow: UnitOfWorkProtocol
    user_id: str = field(kw_only=True)
    dry_run: bool = field(kw_only=True)
    tally: _Tally = field(factory=_Tally, init=False)

    async def execute(
        self, candidates: Sequence[Entity], emitter: ProgressEmitter
    ) -> None:
        """Look up every candidate, closing a window every ``_WINDOW_SIZE``."""
        async with tracked_operation(
            emitter,
            f"Identifying {self.recipe.kind}s against MusicBrainz",
            # None, not 0: nothing due is the steady state, and a zero total is
            # rejected as a malformed operation.
            total_items=len(candidates) or None,
        ) as operation_id:
            for window in batched(candidates, _WINDOW_SIZE, strict=False):
                identified: list[Identified[Entity, Lookup]] = []
                unresolved: list[UUID] = []
                for entity in window:
                    self.tally.processed += 1
                    found = await self._identify(entity)
                    if found is None:
                        self.tally.unresolved += 1
                        unresolved.append(entity.id)
                    else:
                        if self.recipe.mbid_of(entity) is None:
                            self.tally.identified += 1
                        identified.append(found)

                    await emitter.emit_progress(
                        create_progress_event(
                            operation_id,
                            current=self.tally.processed,
                            total=len(candidates),
                            message=f"Looked up {self.recipe.label(entity)}",
                        )
                    )

                await self._complete(window)
                if self.dry_run:
                    self.tally.mappings += self.recipe.preview(identified)
                else:
                    await self._flush(identified, unresolved)

    async def _complete(self, window: Sequence[Entity]) -> None:
        """Let the recipe finish a window. A fault costs only what it would add."""
        kind = self.recipe.kind
        try:
            faults = await self.recipe.complete(window)
        except Exception as error:
            logger.warning(
                "Window completion failed",
                kind=kind,
                entities=len(window),
                exc_info=True,
            )
            faults = [f"{type(error).__name__}: {error}"]
        for fault in faults:
            self._record_issue(f"{len(window)} {kind}s", fault)

    async def _identify(self, entity: Entity) -> Identified[Entity, Lookup] | None:
        """The MusicBrainz statement to act on, or ``None``.

        An entity already anchored on an MBID is refreshed through it and never
        name-searched: the anchor is the strongest evidence there is, and a
        search would only reopen a collision the anchor closed.

        A provider fault is one entity's problem, not the run's — the client
        has already retried what is worth retrying, so the failure is recorded
        and the loop moves on.
        """
        try:
            if anchor := self.recipe.mbid_of(entity):
                lookup = await self.recipe.lookup(anchor)
                if lookup is None:
                    return None
                return Identified(entity, lookup, self.recipe.anchor_evidence())
            hits = await self.recipe.search(entity)
        except Exception as error:
            logger.warning(
                "Enrichment lookup failed",
                kind=self.recipe.kind,
                name=self.recipe.label(entity),
                entity_id=str(entity.id),
                exc_info=True,
            )
            self._record_issue(
                self.recipe.label(entity), f"{type(error).__name__}: {error}"
            )
            return None

        chosen = self._choose_hit(entity, hits)
        if chosen is None:
            return None
        hit, evidence = chosen
        return Identified(entity, await self._full_record(entity, hit), evidence)

    def _choose_hit(
        self, entity: Entity, hits: Sequence[Lookup]
    ) -> tuple[Lookup, MatchEvidence] | None:
        """The one hit a name search may be acted on, or ``None``.

        Exactly one agreeing hit is an answer; two or more is a collision,
        which is Justice, Jungle and Tourist on every service. A collision
        returns nothing rather than the better-ranked of two arbitrary
        orderings.
        """
        agreeing = [
            (hit, evidence)
            for hit in hits
            if (evidence := self.recipe.agree(entity, hit)) is not None
        ]
        if not agreeing:
            return None
        if len(agreeing) > 1:
            self.tally.ambiguous += 1
            logger.info(
                "Ambiguous search — leaving unidentified",
                kind=self.recipe.kind,
                name=self.recipe.label(entity),
                hits=[hit.mbid for hit, _ in agreeing],
            )
            return None

        hit, evidence = agreeing[0]
        accepted = create_evaluation_service().should_accept_match(
            evidence.final_score, "artist_title"
        )
        return (hit, evidence) if accepted else None

    async def _full_record(self, entity: Entity, hit: Lookup) -> Lookup:
        """The search hit re-read by MBID, or the hit itself when that fails.

        A search response states no relations — only a lookup asks for
        ``url-rels`` — so acting on the hit alone seeds no other service's ids
        and leaves them to a second run. One extra request per newly identified
        entity buys them on the first pass.

        A failed re-read never unidentifies the entity: the hit still states
        the identity, and the ids come next pass.
        """
        try:
            full = await self.recipe.lookup(hit.mbid)
        except Exception as error:
            logger.warning(
                "Lookup after search failed — keeping the search hit",
                kind=self.recipe.kind,
                name=self.recipe.label(entity),
                mbid=hit.mbid,
                exc_info=True,
            )
            self._record_issue(
                self.recipe.label(entity),
                f"lookup after search: {type(error).__name__}: {error}",
            )
            return hit
        if full is None:
            self._record_issue(
                self.recipe.label(entity),
                f"lookup after search did not resolve {hit.mbid}",
            )
            return hit
        return full

    async def _flush(
        self, identified: Sequence[Identified[Entity, Lookup]], unresolved: list[UUID]
    ) -> None:
        """Write one window, claim its mappings, and commit."""
        claims = await self.recipe.write(identified, unresolved, user_id=self.user_id)
        if claims:
            await self._claim_mappings(claims)
        await commit_batch(self.uow)

    async def _claim_mappings(self, claims: Sequence[MappingClaim[Entity]]) -> None:
        """Map the claimed records, and record an issue for each refused claim.

        A claim is refused when another entity already maps the record.
        Splitting or merging the two entities is a decision for their owner,
        not for a trickle-scheduled background pass.
        """
        kind = self.recipe.kind
        connectors = self.recipe.connectors
        assertion = await connectors.claim_mappings([
            {
                "user_id": self.user_id,
                f"{kind}_id": claim.entity.id,
                f"connector_{kind}_id": claim.record_id,
                "connector_name": claim.service,
                "match_method": claim.match_method,
                "confidence": claim.evidence.final_score,
                "confidence_evidence": claim.evidence.as_dict(),
            }
            for claim in claims
        ])
        self.tally.mappings += len(assertion.created)
        if not assertion.held:
            return

        holders = await connectors.find_owners_by_record_ids(
            list(assertion.held), user_id=self.user_id
        )
        for claim in claims:
            if assertion.held.get(claim.record_id) in {None, claim.entity.id}:
                continue
            if claim.service == MUSICBRAINZ:
                self.tally.shared_mbid += 1
            self._record_issue(
                self.recipe.label(claim.entity),
                f"{claim.service} id {claim.identifier} already maps to "
                f"{self.recipe.label(holders[claim.record_id])} — mapping left as is",
            )

    def _record_issue(self, subject: str, reason: str) -> None:
        self.tally.issues.append({self.recipe.kind: subject, "reason": reason[:300]})


def _build_result(kind: EntityKind, tally: _Tally, *, dry_run: bool) -> OperationResult:
    """Render the run's counters as a reportable result.

    Significance 2 is left free for the recipe's own count.
    """
    noun = kind.title()
    result = OperationResult(
        operation_name=f"{noun} Enrichment{' (dry run)' if dry_run else ''}"
    )
    result.metadata["dry_run"] = dry_run
    metrics = result.summary_metrics
    metrics.add(
        f"{kind}s_processed", tally.processed, f"{noun}s Processed", significance=0
    )
    # Named ``resolved`` because that is the vocabulary
    # ``OperationResult.is_partial_failure`` reads: a run that identified
    # entities and hit a few provider faults is partial, not failed.
    metrics.add("resolved", tally.identified, f"{noun}s Identified", significance=1)
    metrics.add("mappings_seeded", tally.mappings, "Mappings Seeded", significance=3)
    metrics.add("unresolved", tally.unresolved, "Unresolved", significance=4)
    # The unresolved entities that more than one MusicBrainz record matches.
    if tally.ambiguous:
        metrics.add(
            "ambiguous", tally.ambiguous, "Ambiguous (Several Matches)", significance=5
        )
    # Only when it happened: two canonical entities on one MBID is rare enough
    # that a permanent zero row would be noise in every summary.
    if tally.shared_mbid:
        metrics.add(
            "shared_mbid", tally.shared_mbid, "Shared MBID (not mapped)", significance=6
        )
    if tally.issues:
        kept: list[JsonValue] = [dict(issue) for issue in tally.issues[:_MAX_ISSUES]]
        metrics.add("errors", len(tally.issues), "Errors", significance=7)
        result.metadata[RESOLUTION_FAILURES_KEY] = kept
        result.metadata[RESOLUTION_FAILURES_TRUNCATED_KEY] = len(tally.issues) - len(
            kept
        )
    return result
