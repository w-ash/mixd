"""Many questions to MusicBrainz in few requests."""

from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from itertools import batched
from typing import Final

import httpx2
from pydantic import ValidationError

from src.config import get_logger
from src.domain.exceptions import ServiceUnavailableError
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.connectors.musicbrainz.client import SearchTooBroadError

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


type Ask[Key: Hashable, Answer] = Callable[
    [Sequence[Key]], Awaitable[Mapping[Key, Answer]]
]


async def ask_in_batches[Key: Hashable, Answer](
    keys: Sequence[Key], size: int, ask: Ask[Key, Answer]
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
            found |= await _ask_or_split(batch, ask)
            asked += len(batch)
    except ServiceUnavailableError as error:
        logger.warning(
            "MusicBrainz did not answer a batch",
            unanswered=len(distinct) - asked,
            error=str(error),
        )
    return BatchAnswers(found, frozenset(distinct[asked:]))


async def _ask_or_split[Key: Hashable, Answer](
    batch: Sequence[Key], ask: Ask[Key, Answer]
) -> dict[Key, Answer]:
    """One batch, or its halves when it has no usable answer as a whole.

    So a question that MusicBrainz refuses costs only itself, and one with too
    many hits does not push out the hits of another.
    """
    try:
        return dict(await ask(batch))
    except (httpx2.HTTPStatusError, ValidationError, SearchTooBroadError) as error:
        if len(batch) == 1:
            logger.warning(
                "MusicBrainz has no usable answer", key=str(batch[0]), error=str(error)
            )
            return {}
        middle = len(batch) // 2
        return {
            **await _ask_or_split(batch[:middle], ask),
            **await _ask_or_split(batch[middle:], ask),
        }
