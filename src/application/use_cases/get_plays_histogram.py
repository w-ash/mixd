"""Plays-over-time histogram (v0.10.4) — feeds the chart date navigator."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Final, Literal
from uuid import UUID

from attrs import define, field

from src.application.use_cases._shared.command_validators import as_utc
from src.domain.repositories.uow import UnitOfWorkProtocol

type HistogramBucket = Literal["day", "week", "month"]

# Span → bin size (starting point, revisit against real chart density).
_DAY_SPAN_MAX: Final = timedelta(days=90)
_WEEK_SPAN_MAX: Final = timedelta(days=730)


@define(frozen=True, slots=True)
class GetPlaysHistogramCommand:
    user_id: str
    since: datetime | None = field(default=None, converter=as_utc)
    until: datetime | None = field(default=None, converter=as_utc)
    service: str | None = None
    track_id: UUID | None = None
    tz: str = "UTC"


@define(frozen=True, slots=True)
class HistogramBin:
    bucket_start: datetime
    count: int


@define(frozen=True, slots=True)
class GetPlaysHistogramResult:
    bins: list[HistogramBin]
    bucket: HistogramBucket


def _bucket_for_span(span: timedelta) -> HistogramBucket:
    if span <= _DAY_SPAN_MAX:
        return "day"
    if span <= _WEEK_SPAN_MAX:
        return "week"
    return "month"


def _next_period(start: datetime, bucket: HistogramBucket) -> datetime:
    match bucket:
        case "day":
            return start + timedelta(days=1)
        case "week":
            return start + timedelta(weeks=1)
        case "month":
            # 32 days from the first are always in the next month.
            return (start + timedelta(days=32)).replace(day=1)


def _with_empty_periods(
    bins: Sequence[tuple[datetime, int]], bucket: HistogramBucket
) -> list[HistogramBin]:
    """Every period from the first with a play to the last, so that a pause shows.

    The starts are local dates without an offset, so a change of the clocks moves
    none. The bucket keeps the number of bins low: about 90 days, 105 weeks, or the
    months of the user's whole history.
    """
    filled: list[HistogramBin] = []
    for start, count in bins:
        while (
            filled and (pause := _next_period(filled[-1].bucket_start, bucket)) < start
        ):
            filled.append(HistogramBin(pause, 0))
        filled.append(HistogramBin(start, count))
    return filled


@define(slots=True)
class GetPlaysHistogramUseCase:
    async def execute(
        self,
        command: GetPlaysHistogramCommand,
        uow: UnitOfWorkProtocol,
    ) -> GetPlaysHistogramResult:
        until = command.until or datetime.now(UTC)

        async with uow:
            plays_repo = uow.get_plays_repository()

            if command.since is not None:
                bucket = _bucket_for_span(until - command.since)
                bins = await plays_repo.get_play_histogram(
                    user_id=command.user_id,
                    bucket=bucket,
                    since=command.since,
                    until=until,
                    service=command.service,
                    track_id=command.track_id,
                    tz=command.tz,
                )
            else:
                # Open range: bin monthly first, then rebin when the observed
                # span turns out narrow. At most two indexed aggregate queries.
                bins = await plays_repo.get_play_histogram(
                    user_id=command.user_id,
                    bucket="month",
                    until=until,
                    service=command.service,
                    track_id=command.track_id,
                    tz=command.tz,
                )
                bucket = "month"
                if bins:
                    observed = _bucket_for_span(until - bins[0][0].replace(tzinfo=UTC))
                    if observed != "month":
                        bucket = observed
                        bins = await plays_repo.get_play_histogram(
                            user_id=command.user_id,
                            bucket=bucket,
                            until=until,
                            service=command.service,
                            track_id=command.track_id,
                            tz=command.tz,
                        )

        return GetPlaysHistogramResult(
            bins=_with_empty_periods(bins, bucket),
            bucket=bucket,
        )
