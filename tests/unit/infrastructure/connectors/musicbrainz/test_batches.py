"""Many questions in few requests, and what an outage leaves open."""

from collections.abc import Sequence

from src.domain.exceptions import ServiceUnavailableError
from src.infrastructure.connectors.musicbrainz.batches import ask_in_batches


async def test_each_key_is_asked_about_once() -> None:
    asked: list[Sequence[str]] = []

    async def ask(batch: Sequence[str]) -> dict[str, str]:
        asked.append(batch)
        return {key: key.upper() for key in batch if key != "c"}

    answers = await ask_in_batches(["a", "b", "a", "c"], 2, ask)

    assert asked == [("a", "b"), ("c",)]
    assert answers.found == {"a": "A", "b": "B"}
    # Asked, and MusicBrainz knows nothing of it.
    assert answers.unanswered == frozenset()


async def test_the_first_outage_ends_the_questions_and_keeps_the_answers() -> None:
    asked: list[Sequence[str]] = []

    async def ask(batch: Sequence[str]) -> dict[str, str]:
        asked.append(batch)
        if "b" in batch:
            raise ServiceUnavailableError("busy")
        return dict.fromkeys(batch, "yes")

    answers = await ask_in_batches(["a", "b", "c"], 1, ask)

    assert asked == [("a",), ("b",)]
    assert answers.found == {"a": "yes"}
    assert answers.unanswered == {"b", "c"}
