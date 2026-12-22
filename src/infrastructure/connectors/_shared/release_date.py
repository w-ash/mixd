"""Release dates as the services state them: a day, a month, or only a year."""

from datetime import UTC, datetime


def parse_release_date(date_str: str, precision: str) -> datetime:
    """The start of the stated day, month, or year, in UTC.

    Raises ``ValueError`` when the text does not have that precision.
    """
    if precision == "year":
        return datetime.strptime(date_str, "%Y").replace(tzinfo=UTC)
    if precision == "month":
        return datetime.strptime(date_str, "%Y-%m").replace(tzinfo=UTC)
    return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=UTC)
