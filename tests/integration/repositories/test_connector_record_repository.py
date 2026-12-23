"""The generic connector-record repository on a table with augmentable columns.

``test_artist_connector_repository.py`` proves the artist instantiation, which
declares none. This proves ``ensure_records`` where an entity does: an existing
row keeps every column it has set, a NULL augmentable column is filled, a NULL
column the shape does not name stays NULL, and two writers racing to fill one
column end with the first value committed. It also proves what every
instantiation inherits: a payload that omits an augmentable column, or a key of a
merged one, does not erase it, and two batches in opposite orders do not deadlock.

The probe table is declared on its own ``DeclarativeBase`` and is never on
``DatabaseModel.metadata``, so the schema gates never see it.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import cast, override
from uuid import UUID, uuid7

from attrs import define, field
import pytest
from pytest_asyncio import fixture as async_fixture
import sqlalchemy as sa
from sqlalchemy import DateTime, MetaData, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.domain.entities.artist import Artist
from src.domain.entities.shared import JsonDict
from src.infrastructure.persistence.database.models import DBArtist
from src.infrastructure.persistence.repositories._shared.connector_records import (
    ConnectorRecordRepository,
    ConnectorRecordShape,
)
from src.infrastructure.persistence.repositories.artist.connector import (
    ArtistMappingRepository,
)
from src.infrastructure.persistence.repositories.artist.mapper import ArtistMapper
from src.infrastructure.persistence.repositories.mappers import BaseModelMapper
from tests.fixtures.contention import racing_sessions, wait_until_blocked
from tests.fixtures.tenants import TEST_USER_ID, as_owner


class _ProbeBase(DeclarativeBase):
    """A registry and metadata of its own — never ``DatabaseModel``'s."""

    metadata = MetaData()


class DBAlbumRecordProbe(_ProbeBase):
    """An album-shaped record table."""

    __tablename__ = "connector_albums_probe"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    connector_name: Mapped[str] = mapped_column(String(32))
    connector_album_identifier: Mapped[str] = mapped_column(String())
    title: Mapped[str] = mapped_column(String())
    label: Mapped[str | None] = mapped_column(String())
    barcode: Mapped[str | None] = mapped_column(String())
    family_identifier: Mapped[str | None] = mapped_column(String())
    raw_metadata: Mapped[JsonDict] = mapped_column(JSONB)
    last_updated: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("connector_name", "connector_album_identifier"),)


@define(frozen=True, slots=True)
class AlbumRecord:
    connector_album_identifier: str
    title: str = "OK Computer"
    label: str | None = None
    barcode: str | None = None
    family_identifier: str | None = None
    raw_metadata: JsonDict = field(factory=dict)
    id: UUID = field(factory=uuid7)


class _ProbeMapper(BaseModelMapper[DBAlbumRecordProbe, AlbumRecord]):
    @override
    @staticmethod
    async def to_domain(db_model: DBAlbumRecordProbe) -> AlbumRecord:
        return AlbumRecord(
            connector_album_identifier=db_model.connector_album_identifier,
            title=db_model.title,
            label=db_model.label,
            barcode=db_model.barcode,
            family_identifier=db_model.family_identifier,
            raw_metadata=db_model.raw_metadata,
            id=db_model.id,
        )

    @override
    @staticmethod
    def to_db(domain_model: AlbumRecord) -> DBAlbumRecordProbe:
        return DBAlbumRecordProbe(
            id=domain_model.id,
            connector_album_identifier=domain_model.connector_album_identifier,
            title=domain_model.title,
            label=domain_model.label,
            barcode=domain_model.barcode,
            family_identifier=domain_model.family_identifier,
            raw_metadata=domain_model.raw_metadata,
        )


class AlbumRecordProbeRepository(
    ConnectorRecordRepository[DBAlbumRecordProbe, AlbumRecord, DBArtist, Artist]
):
    """The record half only; the artist mappings and owner stand in unused."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(
            session,
            model_class=DBAlbumRecordProbe,
            mapper=_ProbeMapper(),
            shape=ConnectorRecordShape(
                identifier_col="connector_album_identifier",
                augment_cols=("barcode", "family_identifier"),
                merge_cols=("raw_metadata",),
            ),
            mappings=ArtistMappingRepository(session),
            owner_model=DBArtist,
            owner_mapper=ArtistMapper(),
        )


@async_fixture
async def repo(db_session: AsyncSession) -> AlbumRecordProbeRepository:
    # The savepoint rollback undoes the DDL.
    async with as_owner(db_session):
        conn = await db_session.connection()
        await conn.run_sync(_ProbeBase.metadata.create_all)
    return AlbumRecordProbeRepository(db_session)


class TestEnsureRecords:
    async def test_only_a_null_augmentable_column_is_filled(
        self, repo: AlbumRecordProbeRepository
    ) -> None:
        stored = await repo.upsert_records(
            "spotify",
            [
                AlbumRecord(
                    "al-1",
                    title="OK Computer",
                    barcode="724385522925",
                    raw_metadata={"popularity": 80},
                )
            ],
        )

        ensured = await repo.ensure_records(
            "spotify",
            [
                AlbumRecord(
                    "al-1",
                    title="OK Computer OKNOTOK",
                    label="XL",
                    barcode="634904078508",
                    family_identifier="mbid-1",
                    raw_metadata={"url": "https://open.spotify.com/album/al-1"},
                )
            ],
        )

        record = ensured["al-1"]
        assert record.id == stored["al-1"].id
        assert record.title == "OK Computer"
        assert record.raw_metadata == {"popularity": 80}
        # Set already, so kept; NULL and augmentable, so filled; NULL and not
        # augmentable, so left for the service itself to state.
        assert record.barcode == "724385522925"
        assert record.family_identifier == "mbid-1"
        assert record.label is None

    async def test_a_caller_that_knows_nothing_erases_nothing(
        self, repo: AlbumRecordProbeRepository
    ) -> None:
        _ = await repo.upsert_records("spotify", [AlbumRecord("al-1", barcode="1")])

        ensured = await repo.ensure_records("spotify", [AlbumRecord("al-1")])

        assert ensured["al-1"].barcode == "1"


class TestUpsertRecords:
    async def test_a_payload_that_omits_an_augmentable_column_keeps_it(
        self, repo: AlbumRecordProbeRepository
    ) -> None:
        _ = await repo.upsert_records(
            "spotify", [AlbumRecord("al-1", label="XL", barcode="1")]
        )

        stored = await repo.upsert_records(
            "spotify",
            [AlbumRecord("al-1", title="OKNOTOK", family_identifier="mbid-1")],
        )

        record = stored["al-1"]
        assert (record.title, record.barcode) == ("OKNOTOK", "1")
        assert record.family_identifier == "mbid-1"
        # The service owns the rest, so its silence there is a statement.
        assert record.label is None

        restated = await repo.upsert_records(
            "spotify", [AlbumRecord("al-1", barcode="2")]
        )
        assert restated["al-1"].barcode == "2"

    async def test_a_merged_column_keeps_the_keys_a_payload_omits(
        self, repo: AlbumRecordProbeRepository
    ) -> None:
        _ = await repo.upsert_records(
            "spotify",
            [AlbumRecord("al-1", raw_metadata={"name": "OKC", "images": ["cover"]})],
        )

        stored = await repo.upsert_records(
            "spotify", [AlbumRecord("al-1", raw_metadata={"name": "OK Computer"})]
        )

        assert stored["al-1"].raw_metadata == {
            "name": "OK Computer",
            "images": ["cover"],
        }

    async def test_the_per_row_fallback_keeps_both_too(
        self, repo: AlbumRecordProbeRepository
    ) -> None:
        _ = await repo.upsert_records(
            "spotify",
            [
                AlbumRecord(
                    "al-1", label="XL", barcode="1", raw_metadata={"images": ["cover"]}
                )
            ],
        )
        # A NULL title breaks the batch statement, so each row is written alone.
        broken = AlbumRecord("al-2", title=cast("str", None))

        stored = await repo.upsert_records(
            "spotify",
            [AlbumRecord("al-1", title="OKNOTOK", raw_metadata={"id": "1"}), broken],
        )

        assert set(stored) == {"al-1"}
        record = stored["al-1"]
        assert (record.title, record.label, record.barcode) == ("OKNOTOK", None, "1")
        assert record.raw_metadata == {"images": ["cover"], "id": "1"}


@async_fixture
async def committing_sessions(
    postgres_url: str, _test_engine: AsyncEngine
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Racing sessions over the probe table, which only the owner can make."""
    async with _test_engine.begin() as conn:
        await conn.run_sync(_ProbeBase.metadata.create_all)
    try:
        async with racing_sessions(postgres_url, user_id=TEST_USER_ID) as factory:
            yield factory
    finally:
        async with _test_engine.begin() as conn:
            await conn.run_sync(_ProbeBase.metadata.drop_all)


@pytest.mark.slow
async def test_two_writers_filling_one_column_keep_the_first_commit(
    committing_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """Both see NULL when they start, so no read before the write can decide it."""
    async with committing_sessions() as session:
        _ = await AlbumRecordProbeRepository(session).upsert_records(
            "spotify", [AlbumRecord("al-1")]
        )
        await session.commit()

    async with committing_sessions() as first, committing_sessions() as second:
        _ = await AlbumRecordProbeRepository(first).ensure_records(
            "spotify", [AlbumRecord("al-1", barcode="first")]
        )
        second_pid = await second.scalar(sa.select(sa.func.pg_backend_pid()))
        async with asyncio.TaskGroup() as tg:
            racing = tg.create_task(
                AlbumRecordProbeRepository(second).ensure_records(
                    "spotify", [AlbumRecord("al-1", barcode="second")]
                )
            )
            await wait_until_blocked(first, second_pid)
            await first.commit()
        await second.commit()

    assert racing.result()["al-1"].barcode == "first"


@pytest.mark.slow
@pytest.mark.parametrize("write", ["ensure_records", "upsert_records"])
async def test_two_batches_in_opposite_orders_do_not_deadlock(
    committing_sessions: async_sessionmaker[AsyncSession], write: str
) -> None:
    """The table is global, so two users' imports write the same records.

    ``gate`` holds a row in the middle of each batch until both writers wait:
    in caller order each would by then hold the row the other takes last.
    """

    def batch(*identifiers: str) -> list[AlbumRecord]:
        return [AlbumRecord(identifier) for identifier in identifiers]

    async def write_and_commit(session: AsyncSession, records: list[AlbumRecord]):
        stored = await getattr(AlbumRecordProbeRepository(session), write)(
            "spotify", records
        )
        await session.commit()
        return set(stored)

    async with committing_sessions() as session:
        _ = await AlbumRecordProbeRepository(session).upsert_records(
            "spotify", batch("a", "m1", "m2", "z")
        )
        await session.commit()

    async with (
        committing_sessions() as gate,
        committing_sessions() as one,
        committing_sessions() as two,
    ):
        _ = await gate.execute(
            sa
            .select(DBAlbumRecordProbe.id)
            .where(DBAlbumRecordProbe.connector_album_identifier.in_(["m1", "m2"]))
            .with_for_update()
        )
        pids = [
            await session.scalar(sa.select(sa.func.pg_backend_pid()))
            for session in (one, two)
        ]
        async with asyncio.TaskGroup() as tg:
            forward = tg.create_task(write_and_commit(one, batch("a", "m1", "z")))
            backward = tg.create_task(write_and_commit(two, batch("z", "m2", "a")))
            for pid in pids:
                await wait_until_blocked(gate, pid)
            await gate.commit()

    assert forward.result() == {"a", "m1", "z"}
    assert backward.result() == {"a", "m2", "z"}
