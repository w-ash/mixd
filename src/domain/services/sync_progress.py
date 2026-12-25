"""How far a sync has come, and when it stops.

Every sync, in either direction, keeps these rules:

- A mark ("read until", "archived") moves over what was read, and over a failure
  that is remembered and gets a try of its own. It moves over nothing else.
- One bad song doesn't stop, repeat or hide the others, in this run or the next.
- A limit bounds what is written. Attempts have a bound too, so an outage ends a
  run early.
- A time in the future is never a mark.
"""

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final, Self
from uuid import UUID

from attrs import define

_BEGINNING: Final = datetime.min.replace(tzinfo=UTC)


@define(frozen=True, slots=True)
class LikesMark:
    """How far the imports of a service's likes have read.

    It moves when an import has read every like that it had to read. A song that
    can't be stored doesn't hold it back: the next import reads back to that song,
    once. A song that fails then too has had its second try.
    """

    # Whose likes these are at the service. "": it doesn't say.
    account: str = ""
    # Every like before this time was read. None: no import has read them all.
    read_until: datetime | None = None
    # When the oldest song was liked that waits for its second try.
    retry_from: datetime | None = None

    @classmethod
    def parse(cls, cursor: str | None, *, account: str, now: datetime) -> Self:
        """The mark that ``cursor`` holds for the account that is connected now.

        What can't be a mark counts as none, and so does the mark of another account:
        nobody has read the likes of this one.
        """
        read_until, _, rest = (cursor or "").partition("|")
        retry_from, _, owner = rest.partition("|")
        mark = cls(owner, _moment(read_until), _moment(retry_from))
        if owner != account or mark.read_until is None or mark.read_until > now:
            return cls(account)
        return mark

    @property
    def cursor(self) -> str:
        """The form that a checkpoint keeps, for ``parse``."""
        times = (self.read_until, self.retry_from)
        return "|".join([
            *(moment.isoformat() if moment else "" for moment in times),
            self.account,
        ])

    def is_reached_by(self, liked_at: Sequence[datetime | None]) -> bool:
        """Whether a page ends with a like that no import has to read again.

        The page has the latest like first. Its last date decides, so a song with a
        wrong date in the middle doesn't hide what comes after it.
        """
        dates = [moment for moment in liked_at if moment is not None]
        if self.read_until is None or not dates:
            return False
        return dates[-1] < min(self.read_until, self.retry_from or self.read_until)

    def after(self, began_at: datetime, failed: Iterable[datetime | None]) -> Self:
        """The mark after an import that has read every like that it had to read.

        ``failed`` says when each song was liked that could not be stored; None if
        the service gives no date. A song that was liked before ``read_until`` has
        failed in an earlier import already.
        """
        first_failures = [
            liked_at or _BEGINNING
            for liked_at in failed
            if self.read_until is None
            or (liked_at is not None and liked_at >= self.read_until)
        ]
        return type(self)(self.account, began_at, min(first_failures, default=None))


def _moment(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def failures_in_a_row(before: int, worked: Iterable[bool]) -> int:
    """How many attempts failed since the last one that worked."""
    count = before
    for one_worked in worked:
        count = 0 if one_worked else count + 1
    return count


def in_turn(waiting: Iterable[UUID], last_tried: str | None) -> list[UUID]:
    """The order in which to try what waits: on from the last one that was tried.

    So each one gets its turn, however many before it fail every time.
    """
    ordered = sorted(waiting)
    behind = [one for one in ordered if str(one) <= (last_tried or "")]
    return ordered[len(behind) :] + behind


def read_to(
    mark: datetime | None, start: datetime, end: datetime, *, resolution: timedelta
) -> datetime | None:
    """How far a history is read, now that ``start`` to ``end`` was read as well.

    The next import goes on from the answer. The mark stays if the range begins
    after it, because the time between them is unread, and if the range ends before
    it. Times that are no more than ``resolution`` apart have nothing between them.
    """
    if end <= start:
        return mark
    if mark is None:
        return end
    if start > mark + resolution:
        return mark
    return max(mark, end)
