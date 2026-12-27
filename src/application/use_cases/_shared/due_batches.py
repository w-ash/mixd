"""Work through a whole library's due albums or artists, batch by batch."""

from collections.abc import Awaitable, Callable, Sequence
from itertools import batched
from typing import Final, Protocol
from uuid import UUID

from src.config import get_logger
from src.domain.entities.operations import OperationResult
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.entities.resolution_event import EntityKind

logger = get_logger(__name__)

# One MusicBrainz request holds this many ids. Each batch is saved by itself.
_BATCH_SIZE: Final = 100


class BatchOutcome(Protocol):
    """What the services gave for one batch.

    ``is_outage`` says that MusicBrainz was asked about the batch and answered
    nothing. One that is asked nothing, or that knows nothing, is no outage.
    """

    @property
    def identified(self) -> int: ...

    @property
    def unanswered(self) -> frozenset[UUID]: ...

    @property
    def is_outage(self) -> bool: ...


async def enrich_in_batches(
    kind: EntityKind,
    due: Sequence[UUID],
    enrich: Callable[[Sequence[UUID]], Awaitable[BatchOutcome]],
    *,
    progress_emitter: ProgressEmitter | None = None,
    batch_size: int = _BATCH_SIZE,
) -> OperationResult:
    """Fill in everything that is due, and count what came of it.

    A batch that fails is passed over, but not a second one in a row. The run
    ends early in an outage of MusicBrainz, which every batch asks. A service that
    does not answer costs only its own. What is left stays due, so the next run
    continues.
    """
    emitter = progress_emitter or NullProgressEmitter()
    looked_at = identified = unanswered = failed = 0
    last_one_failed = False
    async with tracked_operation(
        emitter,
        f"Looking up {kind}s",
        # A zero total is rejected, and nothing due is normal.
        total_items=len(due) or None,
    ) as operation_id:
        for batch in batched(due, batch_size, strict=False):
            looked_at += len(batch)
            try:
                outcome = await enrich(batch)
            except Exception:
                if last_one_failed:
                    raise
                logger.exception("Batch not looked up", kind=kind, entities=len(batch))
                failed += len(batch)
                last_one_failed = True
                continue
            last_one_failed = False
            identified += outcome.identified
            unanswered += len(outcome.unanswered)
            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=looked_at,
                    total=len(due),
                    message=f"Identified {identified} of {looked_at} {kind}s",
                )
            )
            if outcome.is_outage:
                break

    noun = f"{kind.title()}s"
    result = OperationResult(operation_name=f"{kind.title()} Enrichment")
    metrics = result.summary_metrics
    metrics.add(f"{kind}s_processed", looked_at, f"{noun} Looked At", significance=0)
    metrics.add("resolved", identified, f"{noun} Identified", significance=1)
    metrics.add("unanswered", unanswered, "No Answer (Run Again)", significance=2)
    if failed:
        metrics.add("errors", failed, "Failed (See the Log)", significance=2)
    metrics.add("left", len(due) - looked_at, "Not Reached", significance=3)
    return result
