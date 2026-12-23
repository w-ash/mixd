"""One declaration per sortable listing: the sort key, its column, and the
two facts keyset paging needs to know about that column.

Application (cursor codec) and infrastructure (ORDER BY + seek) both read the
same value, so a sort cannot be declared twice and drift.
"""

from collections.abc import Callable, Mapping
from typing import Literal

from attrs import define, evolve, field

type SortDirection = Literal["asc", "desc"]


@define(frozen=True, slots=True)
class KeysetSort:
    """A sortable column and how a page over it is bounded.

    ``key`` names the sort on the wire: it is what the cursor's ``"c"`` field
    carries, so a cursor minted under one sort is refused under another that
    shares its column but not its direction. A registry entry gets its key
    from :func:`sorts`; a standalone sort names it explicitly. ``column`` is
    the model attribute the repository orders by. ``nullable`` columns order
    NULLS LAST and need the keyset's NULL arms; ``is_datetime`` columns travel
    through the cursor as ISO strings. A ``computed`` column is not a column
    of the model: the repository attaches the expression it orders by, selects
    that expression beside each row, and reads the cursor value from it on the
    last row.
    """

    column: str
    direction: SortDirection
    nullable: bool = False
    is_datetime: bool = False
    computed: bool = False
    key: str = field(default="", kw_only=True)

    @property
    def desc(self) -> bool:
        return self.direction == "desc"


def sorts[K: str](
    entries: Mapping[K, KeysetSort], *, scope: str = ""
) -> Mapping[K, KeysetSort]:
    """A sort registry whose every entry's key is the name it is declared under.

    ``scope`` goes in front of the name, for a registry that shares names with
    another: a cursor is refused under any sort but its own.
    """
    return {name: evolve(sort, key=f"{scope}{name}") for name, sort in entries.items()}


def sort_or_default[K: str](
    registry: Mapping[K, KeysetSort], default: K
) -> Callable[[str], K]:
    """A converter to one of the registry's sort names; an unknown one gives ``default``.

    For the listing Commands, so that a programmatic caller never fails on a
    sort. The API's ``Query`` type rejects an unknown sort before it gets here.
    """
    names = {str(name): name for name in registry}
    return lambda raw: names.get(raw, default)
