"""The decisions that every sync shares: how far it came, and when it stops.

The loops that take them are tested with made-up services in
``test_likes_sync_rules.py`` and in the tests of each play importer.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from hypothesis import example, given, strategies as st
import pytest

from src.domain.services.sync_progress import (
    LikesMark,
    failures_in_a_row,
    in_turn,
    read_to,
)

_SECOND = timedelta(seconds=1)


def _day(number: int, *, hour: int = 0) -> datetime:
    return datetime(2026, 5, number, hour, tzinfo=UTC)


class TestLikesMark:
    @given(
        st.text(max_size=250),
        st.datetimes(max_value=_day(1).replace(tzinfo=None), timezones=st.just(UTC)),
        st.none() | st.datetimes(timezones=st.just(UTC)),
    )
    @example("a|b", _day(1), None)
    def test_a_checkpoint_keeps_it(self, account: str, read_until, retry_from):
        mark = LikesMark(account, read_until, retry_from)

        assert LikesMark.parse(mark.cursor, account=account, now=_day(1)) == mark
        # The column has room for 1,024 characters.
        assert len(mark.cursor) < 400

    @pytest.mark.parametrize(
        ("cursor", "account"),
        [
            (None, "mine"),
            (None, ""),
            ("50", ""),
            ("2026-04-01T00:00:00||mine", "mine"),
            ("2026-05-01T00:00:01+00:00||mine", "mine"),
            ("|2026-04-01T00:00:00+00:00|mine", "mine"),
            ("2026-04-01T00:00:00+00:00||theirs", "mine"),
        ],
        ids=[
            "no import yet",
            "no import yet, and no name",
            "the offset of an earlier release",
            "no time zone",
            "a time in the future",
            "only a song to try again",
            "of an account that was connected before",
        ],
    )
    def test_what_cant_be_a_mark_is_none(self, cursor: str | None, account: str):
        """The next import reads every like then, which is slow but loses none."""
        mark = LikesMark.parse(cursor, account=account, now=_day(1))

        assert mark == LikesMark(account)

    @pytest.mark.parametrize(
        ("dates", "reached"),
        [
            ([_day(9), _day(8)], False),
            ([_day(9), _day(4)], True),
            ([_day(9), _day(1), _day(8)], False),
            ([_day(4), None], True),
            ([None, None], False),
            ([_day(5)], False),
            ([], False),
        ],
        ids=[
            "all new",
            "it ends with an old one",
            "an old date between new ones",
            "no date at the end",
            "no dates",
            "as old as the mark",
            "an empty page",
        ],
    )
    def test_the_page_where_an_import_can_stop(self, dates, reached: bool):
        assert LikesMark(read_until=_day(5)).is_reached_by(dates) is reached

    def test_an_import_reads_back_to_a_song_that_waits(self):
        mark = LikesMark(read_until=_day(5), retry_from=_day(2))

        assert not mark.is_reached_by([_day(4), _day(2)])
        assert mark.is_reached_by([_day(2), _day(1)])

    def test_without_a_mark_an_import_reads_all(self):
        assert not LikesMark().is_reached_by([_day(1)])

    @pytest.mark.parametrize(
        ("before", "failed", "retry_from"),
        [
            (None, [], None),
            (None, [_day(4), _day(2)], _day(2)),
            (None, [_day(4), None], datetime.min.replace(tzinfo=UTC)),
            (_day(3), [_day(4), _day(3), _day(2)], _day(3)),
            (_day(3), [_day(2), None], None),
        ],
        ids=[
            "nothing failed",
            "the first import",
            "a song without a date",
            "a new song and one that failed before",
            "only songs that failed before",
        ],
    )
    def test_what_the_next_import_tries_again(self, before, failed, retry_from):
        mark = LikesMark("mine", before, retry_from=_day(1))

        assert mark.after(_day(9), failed) == LikesMark("mine", _day(9), retry_from)


class TestReadTo:
    """The answer is a time up to which nothing is unread."""

    @given(
        ranges=st.lists(
            st.tuples(st.integers(0, 30), st.integers(0, 30)), min_size=1, max_size=8
        )
    )
    def test_no_order_of_ranges_leaves_a_gap_behind_it(self, ranges):
        mark, begins = None, None
        read: set[int] = set()
        for start, end in ranges:
            before = mark
            read |= set(range(start, end))
            mark = read_to(
                mark,
                _day(1) + timedelta(hours=start),
                _day(1) + timedelta(hours=end),
                resolution=_SECOND,
            )
            if mark is None:
                continue
            begins = start if before is None else begins
            assert before is None or mark >= before
            reached = int((mark - _day(1)).total_seconds() // 3600)
            assert set(range(begins, reached)) <= read

    @pytest.mark.parametrize(
        ("gap", "reached"), [(_SECOND, _day(3)), (2 * _SECOND, _day(2))]
    )
    def test_the_next_second_follows_without_a_gap(self, gap, reached: datetime):
        """A service gives whole seconds, so nothing is between two of them."""
        assert read_to(_day(2), _day(2) + gap, _day(3), resolution=_SECOND) == reached

    def test_a_range_without_any_time_in_it_reads_nothing(self):
        assert read_to(None, _day(2), _day(2), resolution=_SECOND) is None


class TestInTurn:
    def test_the_last_one_that_was_tried_comes_last(self):
        one, two, three = (UUID(int=number) for number in (1, 2, 3))

        assert in_turn([three, one, two], str(two)) == [three, one, two]

    @given(st.sets(st.uuids(), max_size=8), st.none() | st.uuids())
    def test_it_goes_on_after_the_last_one(self, waiting: set[UUID], last: UUID | None):
        order = in_turn(waiting, None if last is None else str(last))

        assert sorted(order) == sorted(waiting)
        later = [one for one in order if last is None or one > last]
        assert order == sorted(later) + sorted(waiting - set(later))


@pytest.mark.parametrize(
    ("worked", "count"),
    [([], 3), ([False, False], 5), ([True], 0), ([False, True, False], 1)],
)
def test_one_that_works_ends_the_row(worked: list[bool], count: int):
    assert failures_in_a_row(3, worked) == count
