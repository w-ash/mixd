"""``VALUES`` tables that carry a batch into one statement."""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import Values, column, values
from sqlalchemy.dialects.postgresql import UUID as PGUUID


def uuid_pairs(name: str, key: str, value: str, pairs: Mapping[UUID, UUID]) -> Values:
    """A mapping of ids as a ``VALUES`` table with two columns."""
    return values(
        column(key, PGUUID(as_uuid=True)),
        column(value, PGUUID(as_uuid=True)),
        name=name,
    ).data(list(pairs.items()))
