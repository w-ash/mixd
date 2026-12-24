"""The enrichment loop: identify stored entities against MusicBrainz, in windows.

A run asks MusicBrainz about every entity that is due when it starts, or about
``limit`` of them, and writes what it learned one window at a time. An
:class:`EnrichmentRecipe` supplies what differs per entity: the queries, what
counts as agreement, and the rows a window writes.

A whole library can take days, so a run reads the entities in batches, and
keeps only the ids of those behind it. It ends early when MusicBrainz answers
for none of a batch.

No provider call is awaited between a window's first write and its commit. The
answers of a window are all held in memory, then written and committed
together, so the run locks no row while it waits on MusicBrainz. An
interruption loses only the current window, and those entities are still due on
the next run. So are those of a window that waited too long for another
transaction. A window that the database refuses is rolled back alone, reported,
and sent to the back of the queue. The recipe is told which entities a service
outage left unanswered, and decides when they are due again.

A name search never decides anything on its own. A hit counts only when the
recipe says it agrees exactly, and exactly one hit may agree. A tie leaves the
entity unidentified, and is counted.
"""

from collections.abc import Awaitable, Collection, Sequence, Set as AbstractSet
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
from src.domain.exceptions import ServiceUnavailableError
from src.domain.repositories.connector_record import (
    ConnectorRecordRepositoryProtocol,
)
from src.domain.repositories.errors import is_transient_contention
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

MUSICBRAINZ: Final = "musicbrainz"

# Entities per candidate read.
_BATCH_SIZE: Final = 500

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


@define(frozen=True, slots=True)
class WindowWrites[Entity: CanonicalEntity]:
    """What a recipe wrote for one window, and the mappings to claim for it.

    ``joined`` counts the entities that became part of another one.
    """

    claims: Sequence[MappingClaim[Entity]] = ()
    filled: int = 0
    joined: int = 0


@define(frozen=True, slots=True)
class Prepared[Entity: CanonicalEntity]:
    """A window ready for its lookups, and the faults to report."""

    window: Sequence[Entity]
    faults: Sequence[str] = ()


class EnrichmentRecipe[
    Entity: CanonicalEntity,
    Lookup: MusicBrainzRecord,
    Record,
](Protocol):
    """What the loop needs to know about one kind of entity."""

    kind: ClassVar[EntityKind]
    # Entities per commit. Small because each one costs a second of wall clock
    # at MusicBrainz' rate limit, and an interruption loses the window.
    window_size: ClassVar[int]
    # Whether two entities on one MusicBrainz id are normal. If not, the second
    # one is an issue for its owner to settle.
    shares_mbids: ClassVar[bool]
    # The recipe's own count, of the windows that were committed.
    filled: int

    @property
    def connectors(self) -> ConnectorRecordRepositoryProtocol[Record, Entity]:
        """The entity's connector records, and the mappings to claim them on."""
        ...

    def count_due(self, *, user_id: str, older_than: datetime) -> Awaitable[int]:
        """How many entities are due for a look."""
        ...

    def candidates(
        self,
        *,
        user_id: str,
        older_than: datetime,
        limit: int,
        excluding: Collection[UUID],
    ) -> Awaitable[Sequence[Entity]]:
        """The entities due for a look, least recently touched first.

        Leaves out ``excluding``, the ones that this run has looked at.
        """
        ...

    def label(self, entity: Entity) -> str:
        """The name a person knows the entity by."""
        ...

    def mbid_of(self, entity: Entity) -> str | None:
        """The MusicBrainz id the entity already carries."""
        ...

    def search(self, entity: Entity) -> Awaitable[Sequence[Lookup] | None]:
        """The search hits for an entity that carries no MusicBrainz id.

        None when it has nothing to search by, so MusicBrainz was not asked.
        """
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

    def prepare(self, window: Sequence[Entity]) -> Awaitable[Prepared[Entity]]:
        """Read what else a window needs, from any provider but MusicBrainz.

        Awaited once a window, before its first lookup. It holds what it read
        for :meth:`write`, and can correct the entities that are looked up.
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
        unanswered: AbstractSet[UUID],
        user_id: str,
    ) -> Awaitable[WindowWrites[Entity]]:
        """Write what a window learned and return the mappings to claim.

        One statement per table (one per service for connector records), the
        global tables first and in the same order on every run, so that two
        users' runs cannot deadlock. It makes no provider call, and it marks
        every entity it is given as visited: that sends the ``unresolved`` ones,
        which MusicBrainz did not identify, out of the way of the next run. It
        can run twice for one window, so it changes no state of the recipe.
        ``unanswered`` are the unresolved that a MusicBrainz outage left open.
        """
        ...

    def mark_visited(
        self,
        entity_ids: Sequence[UUID],
        *,
        unanswered: AbstractSet[UUID],
        user_id: str,
    ) -> Awaitable[None]:
        """Take entities out of the way of the next run, with no other change."""
        ...


@define(slots=True)
class _Tally:
    """Counters across the run, and the first per-entity failures."""

    processed: int = 0
    identified: int = 0
    mappings: int = 0
    unresolved: int = 0
    ambiguous: int = 0
    shared_mbid: int = 0
    joined: int = 0
    errors: int = 0
    issues: list[JsonDict] = field(factory=list)


@define(slots=True)
class _Window[Entity: CanonicalEntity, Lookup: MusicBrainzRecord]:
    """What MusicBrainz answered for one window.

    ``unanswered`` are the ``unresolved`` entities that an outage left open.
    """

    identified: list[Identified[Entity, Lookup]] = field(factory=list)
    unresolved: list[UUID] = field(factory=list)
    unanswered: set[UUID] = field(factory=set)

    @property
    def entity_ids(self) -> list[UUID]:
        return [*(found.entity.id for found in self.identified), *self.unresolved]


@define(frozen=True, slots=True)
class _Claimed:
    """What became of a window's claims. ``refused`` pairs a subject and a reason."""

    mappings: int = 0
    shared_mbid: int = 0
    refused: Sequence[tuple[str, str]] = ()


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
    """Run one enrichment pass over every entity due for it, or ``limit`` of them.

    The caller has entered ``uow``; this commits it after each candidate read
    and once per window. A dry run makes the same lookups and writes nothing.
    """
    run = _Run(recipe, uow, user_id=user_id, older_than=older_than, dry_run=dry_run)
    await run.execute(limit, progress_emitter or NullProgressEmitter())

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
    older_than: datetime = field(kw_only=True)
    dry_run: bool = field(kw_only=True)
    tally: _Tally = field(factory=_Tally, init=False)
    # Looked at by this run. Some stay due: a dry run marks nothing, a window can
    # fail to write, and an artist that no one identified is always due.
    _seen: set[UUID] = field(factory=set[UUID], init=False)
    # What MusicBrainz did with the batch in progress.
    _answered: bool = field(default=False, init=False)
    _unanswered: bool = field(default=False, init=False)

    async def execute(self, limit: int | None, emitter: ProgressEmitter) -> None:
        """Work through what is due, one batch at a time.

        The count at the start is also the most that the run looks at. So it
        ends, whatever becomes due or stays due in the meantime.
        """
        total = await self.recipe.count_due(
            user_id=self.user_id, older_than=self.older_than
        )
        if limit is not None:
            total = min(total, limit)
        async with tracked_operation(
            emitter,
            f"Identifying {self.recipe.kind}s against MusicBrainz",
            # None, not 0: nothing due is the steady state, and a zero total is
            # rejected as a malformed operation.
            total_items=total or None,
        ) as operation_id:
            while (left := total - self.tally.processed) > 0:
                batch = await self.recipe.candidates(
                    user_id=self.user_id,
                    older_than=self.older_than,
                    limit=min(left, _BATCH_SIZE),
                    excluding=self._seen,
                )
                # Ends the read's transaction, so no connection sits idle in one
                # while the first window, or a dry run, waits on MusicBrainz.
                await commit_batch(self.uow)
                if not batch:
                    break
                self._seen.update(entity.id for entity in batch)
                self._answered = self._unanswered = False
                for entities in batched(batch, self.recipe.window_size, strict=False):
                    await self._work_through(entities, total, operation_id, emitter)
                if self._is_outage() and self.tally.processed < total:
                    self._record_outage(len(batch))
                    break

    async def _work_through(
        self,
        entities: Sequence[Entity],
        total: int,
        operation_id: str,
        emitter: ProgressEmitter,
    ) -> None:
        """Look up one window of entities, then write it."""
        window = _Window[Entity, Lookup]()
        for entity in await self._prepare(entities):
            self.tally.processed += 1
            await self._look_up(entity, window)
            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=self.tally.processed,
                    total=total,
                    message=f"Looked up {self.recipe.label(entity)}",
                )
            )

        if self.dry_run:
            self.tally.mappings += self.recipe.preview(window.identified)
            self._count_identified(window)
        else:
            await self._flush(window)

    def _is_outage(self) -> bool:
        """Whether MusicBrainz was asked about the batch and never answered.

        Single 503s are normal, so one answer is enough to go on.
        """
        return self._unanswered and not self._answered

    async def _look_up(self, entity: Entity, window: _Window[Entity, Lookup]) -> None:
        """Add one entity's answer to the window.

        A provider fault is one entity's problem, not the run's: the client
        has already retried what is worth retrying, so the failure is recorded
        and the loop moves on.
        """
        found = None
        try:
            found = await self._identify(entity)
        except Exception as error:
            is_unanswered = isinstance(error, ServiceUnavailableError)
            logger.warning(
                "Enrichment lookup failed",
                kind=self.recipe.kind,
                name=self.recipe.label(entity),
                entity_id=str(entity.id),
                error=str(error),
                # The stack says nothing about an outage, and there can be many.
                exc_info=not is_unanswered,
            )
            self._record_issue(
                self.recipe.label(entity), f"{type(error).__name__}: {error}"
            )
            if is_unanswered:
                window.unanswered.add(entity.id)
                self._unanswered = True
            else:
                self._answered = True
        if found is None:
            self.tally.unresolved += 1
            window.unresolved.append(entity.id)
        else:
            window.identified.append(found)

    async def _prepare(self, window: Sequence[Entity]) -> Sequence[Entity]:
        """Let the recipe prepare a window. A fault costs only what it would add."""
        kind = self.recipe.kind
        try:
            prepared = await self.recipe.prepare(window)
        except Exception as error:
            logger.warning(
                "Window preparation failed",
                kind=kind,
                entities=len(window),
                exc_info=True,
            )
            prepared = Prepared(window, [f"{type(error).__name__}: {error}"])
        for fault in prepared.faults:
            self._record_issue(f"{len(window)} {kind}s", fault)
        return prepared.window

    async def _identify(self, entity: Entity) -> Identified[Entity, Lookup] | None:
        """The MusicBrainz statement to act on, or ``None``.

        An entity already anchored on an MBID is refreshed through it and never
        name-searched: the anchor is the strongest evidence there is, and a
        search would only reopen a collision the anchor closed.
        """
        if anchor := self.recipe.mbid_of(entity):
            lookup = await self.recipe.lookup(anchor)
            self._answered = True
            if lookup is None:
                return None
            return Identified(entity, lookup, self.recipe.anchor_evidence())

        hits = await self.recipe.search(entity)
        if hits is None:
            return None
        self._answered = True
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
        accepted = create_evaluation_service().should_accept_match(evidence.final_score)
        return (hit, evidence) if accepted else None

    async def _full_record(self, entity: Entity, hit: Lookup) -> Lookup:
        """The search hit re-read by MBID, or the hit itself when that fails.

        A search response states no relations — only a lookup asks for
        ``url-rels`` — so acting on the hit alone seeds no other service's ids
        and leaves them to a second run. One extra request per newly identified
        entity buys them on the first pass.

        A failed re-read does not unidentify the entity: the hit still states
        the identity, and the ids come next pass. An outage does, because the
        entity is soon due again and both questions are asked then.
        """
        try:
            full = await self.recipe.lookup(hit.mbid)
        except ServiceUnavailableError:
            raise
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

    async def _flush(self, window: _Window[Entity, Lookup]) -> None:
        """Write one window and commit. A window that fails costs only itself."""
        try:
            await self._write(window)
        except Exception as error:
            await self._skip(window, error)
        await commit_batch(self.uow)

    async def _write(
        self, window: _Window[Entity, Lookup], *, retry: bool = True
    ) -> None:
        """Write one window and claim its mappings, in a savepoint.

        Contention is about time, not about the rows, so it is worth one more
        try. Only a write that landed is counted.
        """
        try:
            async with self.uow.savepoint():
                written = await self.recipe.write(
                    window.identified,
                    window.unresolved,
                    unanswered=window.unanswered,
                    user_id=self.user_id,
                )
                claimed = await self._claim_mappings(written.claims)
        except Exception as error:
            if not (retry and is_transient_contention(error)):
                raise
            await self._write(window, retry=False)
            return
        self._count_identified(window)
        self.recipe.filled += written.filled
        self.tally.joined += written.joined
        self.tally.mappings += claimed.mappings
        self.tally.shared_mbid += claimed.shared_mbid
        for subject, reason in claimed.refused:
            self._record_issue(subject, reason)

    async def _skip(self, window: _Window[Entity, Lookup], error: Exception) -> None:
        """Report a window that was not written, and let later runs pass it.

        Contention says nothing about the rows, so such a window stays due.
        """
        kind = self.recipe.kind
        entity_ids = window.entity_ids
        logger.error(
            "Enrichment window not written",
            kind=kind,
            entities=len(entity_ids),
            exc_info=error,
        )
        self._record_issue(
            f"{len(entity_ids)} {kind}s",
            f"not written: {type(error).__name__}: {error}",
        )
        if is_transient_contention(error):
            return
        try:
            async with self.uow.savepoint():
                await self.recipe.mark_visited(
                    entity_ids, unanswered=window.unanswered, user_id=self.user_id
                )
        except Exception:
            logger.warning(
                "Unwritten window stays due",
                kind=kind,
                entities=len(entity_ids),
                exc_info=True,
            )

    def _count_identified(self, window: _Window[Entity, Lookup]) -> None:
        """Count the entities that had no MusicBrainz id before this window."""
        self.tally.identified += sum(
            self.recipe.mbid_of(found.entity) is None for found in window.identified
        )

    async def _claim_mappings(self, claims: Sequence[MappingClaim[Entity]]) -> _Claimed:
        """Map the claimed records, and say which claims were refused.

        A claim is refused when another entity already maps the record.
        Splitting or merging the two entities is a decision for their owner,
        not for a trickle-scheduled background pass.
        """
        if not claims:
            return _Claimed()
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
        refused = [
            claim
            for claim in claims
            if assertion.held.get(claim.record_id) not in {None, claim.entity.id}
        ]
        reported = [
            claim
            for claim in refused
            if claim.service != MUSICBRAINZ or not self.recipe.shares_mbids
        ]
        holders = (
            await connectors.find_owners_by_record_ids(
                list({claim.record_id for claim in reported}), user_id=self.user_id
            )
            if reported
            else {}
        )
        return _Claimed(
            mappings=len(assertion.created),
            shared_mbid=sum(claim.service == MUSICBRAINZ for claim in refused),
            refused=[
                (
                    self.recipe.label(claim.entity),
                    self._refusal(claim, holders[claim.record_id]),
                )
                for claim in reported
            ],
        )

    def _refusal(self, claim: MappingClaim[Entity], holder: Entity) -> str:
        return (
            f"{claim.service} id {claim.identifier} already maps to "
            f"{self.recipe.label(holder)} — mapping left as is"
        )

    def _record_issue(self, subject: str, reason: str, *, first: bool = False) -> None:
        """Count a failure, and keep it if it is one of the first."""
        tally = self.tally
        tally.errors += 1
        tally.issues.insert(
            0 if first else len(tally.issues),
            {self.recipe.kind: subject, "reason": reason[:300]},
        )
        del tally.issues[_MAX_ISSUES:]

    def _record_outage(self, asked: int) -> None:
        """Report why the run ended early, ahead of the entities it lost."""
        kind = self.recipe.kind
        logger.error("Enrichment stopped: MusicBrainz does not answer", kind=kind)
        self._record_issue(
            f"{asked} {kind}s",
            "MusicBrainz answered for none of them, so the run stopped early. "
            "Run it again later to continue.",
            first=True,
        )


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
    # Only when it happened: a permanent zero row would be noise.
    if tally.shared_mbid:
        metrics.add(
            "shared_mbid", tally.shared_mbid, "Shared MBID (not mapped)", significance=6
        )
    if tally.joined:
        metrics.add("joined", tally.joined, f"Joined to Another {noun}", significance=6)
    if tally.errors:
        kept: list[JsonValue] = [dict(issue) for issue in tally.issues]
        metrics.add("errors", tally.errors, "Errors", significance=7)
        result.metadata[RESOLUTION_FAILURES_KEY] = kept
        result.metadata[RESOLUTION_FAILURES_TRUNCATED_KEY] = tally.errors - len(kept)
    return result
