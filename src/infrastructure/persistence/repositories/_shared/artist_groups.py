"""How a read finds the artists that are shown as one.

:func:`shown_as` and :func:`shown_with` are the one place that turns
``artists.lead_id`` into a group. Every read that shows the user artists goes
through them. A read that looks up, matches or stores artists does not: credits,
mappings and favorites stay with the artist that they name.
"""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.orm import aliased

from src.infrastructure.persistence.database.models import DBArtist


def shown_as(artist: type[DBArtist] = DBArtist) -> ColumnElement[UUID]:
    """The artist that a row of ``artists`` is shown as: its lead, or itself."""
    return func.coalesce(artist.lead_id, artist.id)


def shown_with(
    artist_ids: Collection[UUID] | Select[UUID], *, user_id: str
) -> Select[UUID]:
    """The ids of every artist that is shown as one with any of these."""
    asked, member = aliased(DBArtist), aliased(DBArtist)
    leads = select(shown_as(asked)).where(
        asked.id.in_(artist_ids), asked.user_id == user_id
    )
    return select(member.id).where(
        shown_as(member).in_(leads), member.user_id == user_id
    )
