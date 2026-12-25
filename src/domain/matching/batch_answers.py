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

    An ``unanswered`` key got no answer. An ``unusable`` one got an answer that
    says too little, or is no key that the service can be asked about. The
    service knows nothing of a key that is in no field.
    """

    found: Mapping[Key, Answer] = field(factory=dict[Key, Answer])
    unanswered: frozenset[Key] = frozenset()
    unusable: frozenset[Key] = frozenset()


def is_due(
    looked_at: datetime | None,
    mbid: str | None,
    *,
    now: datetime,
    joined: bool = False,
) -> bool:
    """Whether the services are to be asked about an album or an artist.

    Yes when nobody asked yet, and again some time after MusicBrainz did not
    know it. ``joined`` is an artist that is shown with another one: the link that
    proves it can move, so it is asked about again also when it is known.
    """
    if looked_at is None:
        return True
    return (mbid is None or joined) and looked_at < now - ASK_AGAIN_AFTER
