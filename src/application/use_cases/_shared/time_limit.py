"""The time after which a run begins nothing more."""

from collections.abc import Callable
from datetime import timedelta


def time_is_up(
    limit: timedelta | None, clock: Callable[[], float]
) -> Callable[[], bool]:
    """Start the clock. The answer says if the limit is over. None: it never is."""
    began_at = clock()
    return lambda: limit is not None and clock() - began_at >= limit.total_seconds()
