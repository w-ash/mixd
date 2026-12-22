"""The one writer of the four artist-credit tables, and the canonical reader.

``track_artists`` and ``album_artists`` hold canonical credits;
``connector_track_artists`` and ``connector_album_artists`` hold what a service
states. Within a pair only the owner column differs, so each pair has one
function, and it takes the owner column (``DBTrackArtist.track_id``).

``position`` is the credit's index, which makes the row identity ``(owner,
position)``: a re-save at the same position is the same credit changing, not a
new one.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid7

from sqlalchemy import (
    ColumnElement,
    Integer,
    Table,
    case,
    column as sa_column,
    delete,
    values as sa_values,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID, insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from src.domain.entities.track import ArtistCredit, ConnectorArtistCredit
from src.infrastructure.persistence.database.models import DBAlbumArtist, DBTrackArtist

# Written once, on insert.
_INSERT_ONLY = frozenset({"id", "position", "created_at"})


def read_canonical_credits(
    rows: Sequence[DBTrackArtist | DBAlbumArtist],
) -> list[ArtistCredit]:
    """The credits of one owner's loaded rows, in the order given."""
    return [
        ArtistCredit(
            credited_name=row.credited_name,
            artist_id=row.artist_id,
            join_phrase=row.join_phrase,
            role=row.role,
        )
        for row in rows
    ]


async def write_canonical_credits(
    session: AsyncSession,
    owner: InstrumentedAttribute[UUID],
    credits: Mapping[UUID, tuple[str, Sequence[ArtistCredit]]],
) -> None:
    """Keep the canonical credit rows of these owners current.

    ``credits`` gives each owner id its user and its whole credit list. This
    writer never decides ``artist_id`` for a stored credit: a credit whose
    *name is unchanged* keeps the id it already has, and a changed name at
    that position is a different credit, so its id goes with the old name.
    """
    await _write_credits(
        session,
        owner,
        {
            owner_id: [
                {"user_id": user_id, "artist_id": credit.artist_id, **_spelling(credit)}
                for credit in owner_credits
            ]
            for owner_id, (user_id, owner_credits) in credits.items()
        },
        kept_with_name="artist_id",
    )


async def write_connector_credits(
    session: AsyncSession,
    owner: InstrumentedAttribute[UUID],
    credits: Mapping[UUID, tuple[str, Sequence[ConnectorArtistCredit]]],
    connector_artist_ids: Mapping[tuple[str, str], UUID],
) -> None:
    """Keep the connector credit rows of these owners current.

    ``credits`` gives each owner id its connector and its whole credit list,
    and ``connector_artist_ids`` the stored ``connector_artists`` row of each
    ``(connector, artist identifier)``. A credit with no identifier, or with
    one that has no row, points at nothing and keeps its name. A connector
    credit is the service's own statement, so the latest one wins outright.
    """
    await _write_credits(
        session,
        owner,
        {
            owner_id: [
                {
                    "connector_artist_id": (
                        connector_artist_ids.get((
                            connector,
                            credit.connector_artist_identifier,
                        ))
                        if credit.connector_artist_identifier is not None
                        else None
                    ),
                    **_spelling(credit),
                }
                for credit in owner_credits
            ]
            for owner_id, (connector, owner_credits) in credits.items()
        },
    )


def _spelling(credit: ArtistCredit | ConnectorArtistCredit) -> dict[str, object]:
    """The columns every credit table shares."""
    return {
        "credited_name": credit.credited_name,
        "join_phrase": credit.join_phrase,
        "role": credit.role,
    }


async def _write_credits(
    session: AsyncSession,
    owner: InstrumentedAttribute[UUID],
    credits: Mapping[UUID, Sequence[Mapping[str, object]]],
    *,
    kept_with_name: str | None = None,
) -> None:
    """Upsert each owner's credit rows, then delete the rows past its last one.

    One statement each for the whole batch. ``kept_with_name`` names a column
    that a conflicting row keeps while its ``credited_name`` is unchanged, and
    loses otherwise; every other column takes the incoming value.
    """
    if not credits:
        return
    table = cast(Table, owner.table)
    now = datetime.now(UTC)
    rows = [
        {
            **credit,
            owner.key: owner_id,
            "position": position,
            "id": uuid7(),
            "created_at": now,
            "updated_at": now,
        }
        # In owner order, so that two batches lock shared rows alike.
        for owner_id in sorted(credits)
        for position, credit in enumerate(credits[owner_id])
    ]
    if rows:
        stmt = pg_insert(table).values(rows)
        incoming: dict[str, ColumnElement[object]] = {
            name: stmt.excluded[name]
            for name in rows[0]
            if name not in _INSERT_ONLY and name != owner.key
        }
        if kept_with_name is not None:
            incoming[kept_with_name] = case(
                (
                    table.c.credited_name == stmt.excluded.credited_name,
                    table.c[kept_with_name],
                ),
                else_=None,
            )
        _ = await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[owner.key, "position"], set_=incoming
            )
        )

    extents = sa_values(
        sa_column("owner_id", PGUUID(as_uuid=True)),
        sa_column("credit_count", Integer),
        name="credit_extents",
    ).data([
        (owner_id, len(owner_credits)) for owner_id, owner_credits in credits.items()
    ])
    _ = await session.execute(
        delete(table).where(
            table.c[owner.key] == extents.c.owner_id,
            table.c.position >= extents.c.credit_count,
        )
    )
