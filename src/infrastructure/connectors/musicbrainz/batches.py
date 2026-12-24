"""Many questions to MusicBrainz in few requests."""

from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from itertools import batched
from typing import Final

from src.config import get_logger
from src.domain.exceptions import ServiceUnavailableError
from src.domain.matching.batch_answers import BatchAnswers

# How many ids, or names, one search asks about. A name brings more hits.
IDS_PER_REQUEST: Final = 100
NAMES_PER_REQUEST: Final = 10

logger = get_logger(__name__).bind(service="musicbrainz")


def any_of(field: str, values: Iterable[str]) -> str:
    """A Lucene query for the records with one of the values, which are ids.

    >>> any_of("barcode", ["720642442524", "634904078164"])
    'barcode:(720642442524 OR 634904078164)'
    """
    return f"{field}:({' OR '.join(values)})"


async def ask_in_batches[Key: Hashable, Answer](
    keys: Sequence[Key],
    size: int,
    ask: Callable[[Sequence[Key]], Awaitable[Mapping[Key, Answer]]],
) -> BatchAnswers[Key, Answer]:
    """Ask about every key once, ``size`` at a time.

    The first batch that MusicBrainz does not answer ends the questions: the
    client has retried by then, and the next batch would wait as long.
    """
    found: dict[Key, Answer] = {}
    asked = 0
    distinct = list(dict.fromkeys(keys))
    try:
        for batch in batched(distinct, size, strict=False):
            found |= await ask(batch)
            asked += len(batch)
    except ServiceUnavailableError as error:
        logger.warning(
            "MusicBrainz did not answer a batch",
            unanswered=len(distinct) - asked,
            error=str(error),
        )
    return BatchAnswers(found, frozenset(distinct[asked:]))
