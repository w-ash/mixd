"""One run over everything that is due: what it counts, and when it ends early."""

from collections.abc import Sequence
from uuid import UUID, uuid7

from attrs import define

from src.application.use_cases._shared.due_batches import enrich_in_batches


@define(frozen=True)
class _Outcome:
    identified: int
    unanswered: frozenset[UUID] = frozenset()


async def test_every_batch_is_looked_up_and_counted() -> None:
    due = [uuid7() for _ in range(250)]
    asked: list[UUID] = []

    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        asked.extend(batch)
        # One of each batch gets no answer, which ends nothing.
        return _Outcome(identified=10, unanswered=frozenset(batch[:1]))

    metrics = (await enrich_in_batches("album", due, enrich)).summary_metrics

    assert asked == due
    assert metrics.get("albums_processed") == 250
    assert metrics.get("resolved") == 30
    assert metrics.get("unanswered") == 3
    assert metrics.get("left") == 0


async def test_a_batch_with_no_answer_at_all_ends_the_run() -> None:
    due = [uuid7() for _ in range(250)]
    batches: list[Sequence[UUID]] = []

    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        batches.append(batch)
        return _Outcome(identified=0, unanswered=frozenset(batch))

    metrics = (await enrich_in_batches("album", due, enrich)).summary_metrics

    assert len(batches) == 1
    assert metrics.get("unanswered") == 100
    assert metrics.get("left") == 150


async def test_nothing_due_is_a_clean_run() -> None:
    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        raise AssertionError(batch)

    result = await enrich_in_batches("album", [], enrich)

    assert not result.is_failure
    assert result.summary_metrics.get("albums_processed") == 0
