"""The generic mapping repository against the tables that hold their first claim.

``test_mapping_supersession.py`` proves the track instantiation. This runs one
suite over ``artist_mappings`` and ``album_mappings``: their own column names, a
plain (not partial) live key, and **no** supersession columns. What is pinned: a
re-assert by the holder is a touch and never a new row; the first claimant of a
key keeps it, in the batch and in the table, and the others are reported; the
election's vacancy guard and reset mode behave as they do for tracks; and the
event lands in ``resolution_events`` under the entity's own kind.

The suite is about the mapping rows alone, so the foreign keys are off for the
test's transaction and an owner or a connector row is just an id.
"""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid7

import pytest
from pytest_asyncio import fixture as async_fixture
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities.shared import JsonDict
from src.domain.repositories.mapping import PrimaryCandidate
from src.infrastructure.persistence.database.models import DBResolutionEvent
from src.infrastructure.persistence.repositories._shared.mapping import (
    MappingRepository,
)
from src.infrastructure.persistence.repositories.album import AlbumMappingRepository
from src.infrastructure.persistence.repositories.artist import ArtistMappingRepository
from tests.fixtures.tenants import TEST_USER_ID, as_owner

_USER = TEST_USER_ID
_OTHER_USER = "mapping-suite-other"


@pytest.fixture(params=["artist", "album"])
def kind(request: pytest.FixtureRequest) -> str:
    return request.param


@async_fixture
async def repo(kind: str, db_session: AsyncSession) -> MappingRepository:
    async with as_owner(db_session):
        _ = await db_session.execute(
            text("SET LOCAL session_replication_role = replica")
        )
    return {"artist": ArtistMappingRepository, "album": AlbumMappingRepository}[kind](
        db_session
    )


def _row(
    repo: MappingRepository,
    owner_id: UUID,
    connector_id: UUID,
    *,
    confidence: int = 80,
    origin: str = "automatic",
    user_id: str = _USER,
    evidence: JsonDict | None = None,
    match_method: str = "direct",
) -> dict[str, object]:
    return {
        "user_id": user_id,
        repo.shape.owner_id_col: owner_id,
        repo.shape.connector_id_col: connector_id,
        "connector_name": "spotify",
        "match_method": match_method,
        "confidence": confidence,
        "confidence_evidence": evidence,
        "origin": origin,
    }


async def _rows(
    db_session: AsyncSession, repo: MappingRepository, connector_id: UUID
) -> list:
    result = await db_session.execute(
        select(repo.model_class)
        .where(repo.columns.connector_id == connector_id)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


def _owner(repo: MappingRepository, row: object) -> UUID:
    return cast("UUID", getattr(row, repo.shape.owner_id_col))


class TestAssertWithoutSupersession:
    async def test_new_key_is_created(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        owner, ca = uuid7(), uuid7()

        outcome = await repo.assert_mappings([_row(repo, owner, ca)])

        assert len(outcome.created) == 1
        assert not outcome.touched
        assert not outcome.superseded
        rows = await _rows(db_session, repo, ca)
        assert [r.id for r in rows] == list(outcome.created)
        assert not hasattr(rows[0], "superseded_at")

    async def test_same_decision_is_a_touch_not_a_row(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        owner, ca = uuid7(), uuid7()
        earlier = datetime.now(UTC) - timedelta(days=1)
        first = await repo.assert_mappings([
            _row(repo, owner, ca) | {"last_seen_at": earlier}
        ])

        outcome = await repo.assert_mappings([
            _row(repo, owner, ca, evidence={"final_score": 0.8})
        ])

        assert outcome.touched == first.created
        assert not outcome.created
        assert not outcome.written
        (row,) = await _rows(db_session, repo, ca)
        assert row.last_seen_at is not None
        assert row.last_seen_at > earlier
        assert row.confidence_evidence == {"final_score": 0.8}

    async def test_a_mixed_batch_tells_inserts_from_touches(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        owner, ca_old, ca_new = uuid7(), uuid7(), uuid7()
        first = await repo.assert_mappings([_row(repo, owner, ca_old)])

        outcome = await repo.assert_mappings([
            _row(repo, owner, ca_old),
            _row(repo, owner, ca_new),
        ])

        assert outcome.touched == first.created
        assert len(outcome.created) == 1
        assert outcome.created[0] == (await _rows(db_session, repo, ca_new))[0].id
        assert [w.id for w in outcome.written] == list(outcome.created)


class TestHoldClaim:
    async def test_a_second_claimant_is_held_and_the_first_keeps_everything(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        first, second, ca = uuid7(), uuid7(), uuid7()
        seen = datetime(2026, 1, 1, tzinfo=UTC)
        created = await repo.assert_mappings([
            _row(repo, first, ca, confidence=60, evidence={"final_score": 0.6})
            | {"last_seen_at": seen}
        ])
        _ = await repo.ensure_primaries(
            [PrimaryCandidate(first, "spotify", ca)], mode="fill"
        )

        outcome = await repo.assert_mappings([
            _row(repo, second, ca, confidence=95, evidence={"final_score": 0.95})
        ])

        assert outcome.held == {ca: first}
        assert not outcome.created
        assert not outcome.touched
        assert not outcome.written
        assert not outcome.primacy_restorations
        assert not outcome.vacated_owners
        (row,) = await _rows(db_session, repo, ca)
        assert row.id == created.created[0]
        assert _owner(repo, row) == first
        assert row.confidence == 60
        assert row.confidence_evidence == {"final_score": 0.6}
        assert row.is_primary is True
        # Someone else's claim is not a re-encounter of this mapping.
        assert row.last_seen_at == seen

    async def test_the_first_claimant_in_a_batch_wins(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        first, second, ca, ca_free = uuid7(), uuid7(), uuid7(), uuid7()

        outcome = await repo.assert_mappings([
            _row(repo, first, ca),
            _row(repo, second, ca),
            _row(repo, second, ca_free),
        ])

        assert outcome.held == {ca: first}
        assert [(w.owner_id, w.connector_id) for w in outcome.written] == [
            (first, ca),
            (second, ca_free),
        ]
        assert outcome.created == tuple(w.id for w in outcome.written)
        assert not outcome.touched
        (row,) = await _rows(db_session, repo, ca)
        assert _owner(repo, row) == first

    async def test_the_holder_is_stamped_behind_an_earlier_claimant(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        """The holder's own row is not the one inserted, and still counts."""
        holder, other, ca = uuid7(), uuid7(), uuid7()
        created = await repo.assert_mappings([
            _row(repo, holder, ca, evidence={"by": "holder"})
            | {"last_seen_at": datetime(2026, 1, 1, tzinfo=UTC)}
        ])
        now = datetime(2026, 2, 1, tzinfo=UTC)

        outcome = await repo.assert_mappings([
            _row(repo, other, ca, evidence={"by": "other"}) | {"last_seen_at": now},
            _row(repo, holder, ca, evidence={"by": "holder"}) | {"last_seen_at": now},
        ])

        assert outcome.held == {ca: holder}
        assert outcome.touched == created.created
        assert not outcome.created
        (row,) = await _rows(db_session, repo, ca)
        assert _owner(repo, row) == holder
        assert row.last_seen_at == now
        assert row.confidence_evidence == {"by": "holder"}

    async def test_the_holders_changed_decision_is_only_a_touch(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        """A weaker re-learn of an id must not replace first-hand provenance."""
        owner, ca = uuid7(), uuid7()
        created = await repo.assert_mappings([
            _row(repo, owner, ca, confidence=100, evidence={"via": "payload"})
            | {"last_seen_at": datetime(2026, 1, 1, tzinfo=UTC)}
        ])
        now = datetime(2026, 2, 1, tzinfo=UTC)

        outcome = await repo.assert_mappings([
            _row(
                repo,
                owner,
                ca,
                confidence=90,
                match_method="mb_url_rel",
                evidence={"via": "rel"},
            )
            | {"last_seen_at": now}
        ])

        assert outcome.touched == created.created
        assert not outcome.held
        assert not outcome.written
        (row,) = await _rows(db_session, repo, ca)
        assert (row.match_method, row.confidence) == ("direct", 100)
        assert row.confidence_evidence == {"via": "payload"}
        assert row.last_seen_at == now

    async def test_a_batch_of_two_users_is_rejected(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        """``held`` names one holder per connector row, and each user has their own."""
        ca = uuid7()

        with pytest.raises(ValueError, match="must belong to one user"):
            _ = await repo.assert_mappings([
                _row(repo, uuid7(), ca),
                _row(repo, uuid7(), ca, user_id=_OTHER_USER),
            ])

        assert await _rows(db_session, repo, ca) == []


class TestClaim:
    async def test_a_refused_row_never_takes_the_election_from_a_new_one(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        holder, owner, taken, free = uuid7(), uuid7(), uuid7(), uuid7()
        _ = await repo.claim_mappings([_row(repo, holder, taken)])

        outcome = await repo.claim_mappings([
            _row(repo, owner, taken),
            _row(repo, owner, free),
        ])

        assert outcome.held == {taken: holder}
        (free_row,) = await _rows(db_session, repo, free)
        assert (_owner(repo, free_row), free_row.is_primary) == (owner, True)
        (taken_row,) = await _rows(db_session, repo, taken)
        assert (_owner(repo, taken_row), taken_row.is_primary) == (holder, True)


class TestElection:
    async def test_fill_promotes_into_a_vacancy_and_respects_an_incumbent(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        owner, ca_a, ca_b = uuid7(), uuid7(), uuid7()
        _ = await repo.assert_mappings([
            _row(repo, owner, ca_a, confidence=70),
            _row(repo, owner, ca_b, confidence=90),
        ])

        promoted = await repo.ensure_primaries(
            [PrimaryCandidate(owner, "spotify", ca_a)], mode="fill"
        )
        assert promoted == [PrimaryCandidate(owner, "spotify", ca_a)]
        assert (await _rows(db_session, repo, ca_a))[0].is_primary is True

        # Occupied: the higher-confidence sibling is not a mandate.
        assert (
            await repo.ensure_primaries(
                [PrimaryCandidate(owner, "spotify", ca_b)], mode="fill"
            )
            == []
        )
        assert (await _rows(db_session, repo, ca_b))[0].is_primary is False

    async def test_reset_deposes_and_elects(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        owner, ca_a, ca_b = uuid7(), uuid7(), uuid7()
        _ = await repo.assert_mappings([
            _row(repo, owner, ca_a),
            _row(repo, owner, ca_b),
        ])
        _ = await repo.ensure_primaries(
            [PrimaryCandidate(owner, "spotify", ca_a)], mode="fill"
        )

        promoted = await repo.ensure_primaries(
            [PrimaryCandidate(owner, "spotify", ca_b)], mode="reset"
        )

        assert promoted == [PrimaryCandidate(owner, "spotify", ca_b)]
        assert (await _rows(db_session, repo, ca_a))[0].is_primary is False
        assert (await _rows(db_session, repo, ca_b))[0].is_primary is True

    async def test_reset_onto_a_stale_id_row_raises_and_keeps_the_incumbent(
        self, db_session: AsyncSession, repo: MappingRepository, kind: str
    ) -> None:
        """A reset that cannot promote what it deposed must not release the
        savepoint: the pair would be left with no primary at all."""
        owner, ca_live, ca_stale = uuid7(), uuid7(), uuid7()
        _ = await repo.assert_mappings([
            _row(repo, owner, ca_live, match_method="direct_import"),
            _row(repo, owner, ca_stale, match_method="direct_import_stale_id"),
        ])
        _ = await repo.ensure_primaries(
            [PrimaryCandidate(owner, "spotify", ca_live)], mode="fill"
        )

        with pytest.raises(ValueError, match=f"promoted 0 of 1 {kind} mapping"):
            _ = await repo.ensure_primaries(
                [PrimaryCandidate(owner, "spotify", ca_stale)], mode="reset"
            )

        # The savepoint rolled back: the deposition never landed, and the
        # transaction is still usable.
        assert (await _rows(db_session, repo, ca_live))[0].is_primary is True
        assert (await _rows(db_session, repo, ca_stale))[0].is_primary is False

    async def test_reset_onto_a_missing_row_raises(
        self, repo: MappingRepository
    ) -> None:
        """The row named was retired (or never asserted) under the caller."""
        owner, ca = uuid7(), uuid7()
        _ = await repo.assert_mappings([_row(repo, owner, ca)])

        with pytest.raises(ValueError, match="promoted 0 of 1"):
            _ = await repo.ensure_primaries(
                [PrimaryCandidate(owner, "spotify", uuid7())], mode="reset"
            )

    async def test_repair_fills_every_vacancy_highest_confidence_first(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        owner, ca_low, ca_high = uuid7(), uuid7(), uuid7()
        _ = await repo.assert_mappings([
            _row(repo, owner, ca_low, confidence=50),
            _row(repo, owner, ca_high, confidence=99),
        ])

        repaired = await repo.repair_missing_primaries(user_id=_USER)

        assert [(r.owner_id, r.connector_id) for r in repaired] == [(owner, ca_high)]
        assert (await _rows(db_session, repo, ca_high))[0].is_primary is True
        assert await repo.repair_missing_primaries(user_id=_USER) == []


class TestManualOverride:
    async def test_pinned_connector_row_is_dropped_for_that_user_only(
        self, repo: MappingRepository
    ) -> None:
        owner, ca = uuid7(), uuid7()
        _ = await repo.assert_mappings([
            _row(repo, owner, ca, origin="manual_override")
        ])

        kept = await repo.filter_manual_overrides([
            _row(repo, uuid7(), ca),
            _row(repo, uuid7(), ca, user_id=_OTHER_USER),
        ])

        assert [row["user_id"] for row in kept] == [_OTHER_USER]


class TestEvents:
    async def test_assertion_records_an_event_of_its_own_kind(
        self, db_session: AsyncSession, repo: MappingRepository, kind: str
    ) -> None:
        owner, ca = uuid7(), uuid7()
        outcome = await repo.assert_mappings([
            _row(repo, owner, ca, confidence=88, evidence={"final_score": 0.88})
        ])

        await repo.record_assertion(outcome)

        result = await db_session.execute(
            select(DBResolutionEvent).where(
                DBResolutionEvent.user_id == _USER,
                DBResolutionEvent.resulting_mapping_id == outcome.created[0],
            )
        )
        (event,) = result.scalars().all()
        assert event.entity_kind == kind
        assert event.event_type == "accepted"
        assert event.track_id == owner
        assert event.connector_track_id == ca
        assert event.confidence == 88
        assert event.score == pytest.approx(0.88)
        assert event.zone == "accept"

    async def test_a_touch_records_nothing(
        self, db_session: AsyncSession, repo: MappingRepository
    ) -> None:
        owner, ca = uuid7(), uuid7()
        first = await repo.assert_mappings([_row(repo, owner, ca)])
        await repo.record_assertion(first)

        await repo.record_assertion(await repo.assert_mappings([_row(repo, owner, ca)]))

        result = await db_session.execute(
            select(DBResolutionEvent.resulting_mapping_id).where(
                DBResolutionEvent.user_id == _USER
            )
        )
        assert list(result.scalars().all()) == list(first.created)
