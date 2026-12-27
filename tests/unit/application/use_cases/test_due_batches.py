"""One run over everything that is due: what it counts, and when it ends early."""

from collections.abc import Sequence
from uuid import UUID, uuid7

from attrs import define
import pytest

from src.application.use_cases._shared.due_batches import enrich_in_batches


@define(frozen=True)
class _Outcome:
    identified: int
    unanswered: frozenset[UUID] = frozenset()
    is_outage: bool = False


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


async def test_an_outage_ends_the_run() -> None:
    due = [uuid7() for _ in range(250)]
    batches: list[Sequence[UUID]] = []

    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        batches.append(batch)
        return _Outcome(identified=0, unanswered=frozenset(batch), is_outage=True)

    metrics = (await enrich_in_batches("album", due, enrich)).summary_metrics

    assert len(batches) == 1
    assert metrics.get("unanswered") == 100
    assert metrics.get("left") == 150


async def test_a_batch_that_stays_due_is_no_outage() -> None:
    """Its service is signed out, and MusicBrainz answered that it knows none of it."""
    due = [uuid7() for _ in range(250)]

    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        return _Outcome(identified=0, unanswered=frozenset(batch))

    metrics = (await enrich_in_batches("album", due, enrich)).summary_metrics

    assert metrics.get("unanswered") == 250
    assert metrics.get("left") == 0


async def test_one_batch_that_fails_is_passed_over() -> None:
    due = [uuid7() for _ in range(250)]

    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        if due[100] in batch:
            raise ValueError("bad row")
        return _Outcome(identified=len(batch))

    result = await enrich_in_batches("album", due, enrich)

    assert result.summary_metrics.get("resolved") == 150
    assert result.summary_metrics.get("errors") == 100
    assert result.is_failure


async def test_two_failures_in_a_row_end_the_run() -> None:
    due = [uuid7() for _ in range(500)]
    batches: list[Sequence[UUID]] = []

    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        batches.append(batch)
        raise ConnectionError("database is gone")

    with pytest.raises(ConnectionError):
        _ = await enrich_in_batches("album", due, enrich)

    assert len(batches) == 2


async def test_nothing_due_is_a_clean_run() -> None:
    async def enrich(batch: Sequence[UUID]) -> _Outcome:
        raise AssertionError(batch)

    result = await enrich_in_batches("album", [], enrich)

    assert not result.is_failure
    assert result.summary_metrics.get("albums_processed") == 0
