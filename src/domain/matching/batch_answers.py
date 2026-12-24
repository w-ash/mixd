"""The answers of a service to one batch of questions, and when to ask again."""

from collections.abc import Hashable, Mapping
from datetime import datetime, timedelta
from typing import Final

from attrs import define, field

# How long "not found" stands. Editors add records all the time.
ASK_AGAIN_AFTER: Final = timedelta(days=90)


@define(frozen=True, slots=True)
class BatchAnswers[Key: Hashable, Answer]:
    """What a service said about each thing it was asked about.

    An ``unanswered`` key got no answer. The service knows nothing of a key
    that is in neither field.
    """

    found: Mapping[Key, Answer] = field(factory=dict[Key, Answer])
    unanswered: frozenset[Key] = frozenset()


def is_due(looked_at: datetime | None, mbid: str | None, *, now: datetime) -> bool:
    """Whether the services are to be asked about an album or an artist.

    Yes when nobody asked yet, and again some time after MusicBrainz did not
    know it.
    """
    if looked_at is None:
        return True
    return mbid is None and looked_at < now - ASK_AGAIN_AFTER
