"""When an album or an artist is asked about."""

from datetime import UTC, datetime, timedelta

import pytest

from src.domain.matching.batch_answers import ASK_AGAIN_AFTER, is_due

NOW = datetime(2026, 12, 24, tzinfo=UTC)
_SECOND = timedelta(seconds=1)


@pytest.mark.parametrize(
    ("looked_at", "mbid", "due"),
    [
        (None, None, True),
        # Identified, but a service did not answer for the rest.
        (None, "rg-1", True),
        (NOW, None, False),
        (NOW - ASK_AGAIN_AFTER, None, False),
        (NOW - ASK_AGAIN_AFTER - _SECOND, None, True),
        (NOW - 10 * ASK_AGAIN_AFTER, "rg-1", False),
    ],
)
def test_what_nobody_knows_is_asked_again_and_what_is_known_never(
    looked_at: datetime | None, mbid: str | None, due: bool
) -> None:
    assert is_due(looked_at, mbid, now=NOW) is due


@pytest.mark.parametrize(
    ("looked_at", "due"),
    [(NOW - ASK_AGAIN_AFTER, False), (NOW - ASK_AGAIN_AFTER - _SECOND, True)],
)
def test_a_joined_artist_is_asked_again_also_when_it_is_known(
    looked_at: datetime, due: bool
) -> None:
    assert is_due(looked_at, "mb-1", now=NOW, joined=True) is due
