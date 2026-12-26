"""Integration tests for ledger resolution write-back (v0.10.0).

``bulk_update_resolution`` matches stored rows by the ledger natural key, not
entity id — re-imported duplicates keep their original stored ids while the
in-memory entities carry fresh ones, and the write-back must still land (that
is what lets a re-import heal rows whose first resolution attempt failed).
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from attrs import evolve
import sqlalchemy as sa

from src.domain.entities import ConnectorTrackPlay, PlaySource, TrackPlay
from src.infrastructure.persistence.database.models import DBConnectorPlay
from src.infrastructure.persistence.database.system_engine import get_system_session
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_play, make_track
from tests.fixtures.tenants import TEST_USER_ID, acting_as

_PLAYED_AT = datetime(2024, 11, 5, 9, 15, 0, tzinfo=UTC)


def _scrobble(
    *,
    played_at: datetime = _PLAYED_AT,
    ms_played: int | None = None,
    track_name: str = "TEST_WriteBackTrack",
    user_id: str = TEST_USER_ID,
) -> ConnectorTrackPlay:
    return make_connector_play(
        service="lastfm",
        artist_name="TEST_WriteBackArtist",
        track_name=track_name,
        played_at=played_at,
        ms_played=ms_played,
        user_id=user_id,
        import_timestamp=datetime.now(UTC),
        import_source="lastfm_api",
        import_batch_id=f"TEST_BATCH_{uuid4()}",
    )


class TestBulkUpdateResolution:
    async def test_write_back_round_trip_by_natural_key(self, db_session):
        uow = get_unit_of_work(db_session)
        connector_repo = uow.get_connector_play_repository()
        track_repo = uow.get_track_repository()

        saved_track = await track_repo.save_track(
            make_track(
                title="TEST_WriteBackTrack",
                artist="TEST_WriteBackArtist",
                connector_track_identifiers={},
            )
        )

        stored_null_ms = _scrobble(ms_played=None)
        stored_with_ms = _scrobble(
            played_at=datetime(2024, 11, 5, 10, 0, 0, tzinfo=UTC), ms_played=201_000
        )
        inserted, _ = await connector_repo.bulk_insert_connector_plays([
            stored_null_ms,
            stored_with_ms,
        ])
        assert inserted == 2

        # Fresh in-memory entities with the SAME natural keys but different
        # ids — the re-import shape. Write-back must still match both rows
        # (NULL ms_played included, via IS NOT DISTINCT FROM).
        reimported_null_ms = _scrobble(ms_played=None)
        reimported_with_ms = _scrobble(
            played_at=datetime(2024, 11, 5, 10, 0, 0, tzinfo=UTC), ms_played=201_000
        )
        assert reimported_null_ms.id != stored_null_ms.id

        resolved_at = datetime.now(UTC)
        updated = await connector_repo.bulk_update_resolution(
            [
                (reimported_null_ms, saved_track.id),
                (reimported_with_ms, saved_track.id),
            ],
            resolved_at=resolved_at,
        )
        assert updated == 2

        rows = (
            (
                await db_session.execute(
                    sa.select(DBConnectorPlay).where(
                        DBConnectorPlay.connector_track_identifier
                        == stored_null_ms.connector_track_identifier
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 2
        for row in rows:
            assert row.resolved_track_id == saved_track.id
            assert row.resolved_at == resolved_at

    async def test_unresolved_rows_query(self, db_session):
        """The partial-index query shape: unresolved = resolved_track_id IS NULL."""
        uow = get_unit_of_work(db_session)
        connector_repo = uow.get_connector_play_repository()
        track_repo = uow.get_track_repository()

        saved_track = await track_repo.save_track(
            make_track(
                title="TEST_UnresolvedTrack",
                artist="TEST_WriteBackArtist",
                connector_track_identifiers={},
            )
        )

        resolved_play = _scrobble(track_name="TEST_UnresolvedTrack_resolved")
        unresolved_play = _scrobble(track_name="TEST_UnresolvedTrack_pending")
        _ = await connector_repo.bulk_insert_connector_plays([
            resolved_play,
            unresolved_play,
        ])
        _ = await connector_repo.bulk_update_resolution(
            [(resolved_play, saved_track.id)], resolved_at=datetime.now(UTC)
        )

        unresolved = (
            (
                await db_session.execute(
                    sa.select(DBConnectorPlay.connector_track_identifier).where(
                        DBConnectorPlay.connector_name == "lastfm",
                        DBConnectorPlay.resolved_track_id.is_(None),
                        DBConnectorPlay.connector_track_identifier.ilike(
                            "%test_unresolvedtrack%"
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert unresolved == [unresolved_play.connector_track_identifier]

    async def test_unresolved_apple_row_excluded_from_projection_fetch(
        self, db_session
    ):
        """Write-back keyed on the apple catalog song id resolves only its own
        row, and the unresolved apple row stays out of the projection's
        resolved-row fetch (``find_resolved_in_window`` — the query the
        projection service runs over the window)."""
        uow = get_unit_of_work(db_session)
        connector_repo = uow.get_connector_play_repository()
        track_repo = uow.get_track_repository()
        user_id = TEST_USER_ID

        saved_track = await track_repo.save_track(
            make_track(
                title="TEST_AppleProjectionTrack",
                artist="TEST_AppleArtist",
                connector_track_identifiers={},
            )
        )

        def _apple_play(track_name: str, song_id: str) -> ConnectorTrackPlay:
            return make_connector_play(
                service="apple",
                artist_name="TEST_AppleArtist",
                track_name=track_name,
                played_at=_PLAYED_AT,
                user_id=user_id,
                service_metadata={"song_id": song_id},
                import_timestamp=datetime.now(UTC),
                import_source="apple_api",
                import_batch_id=f"TEST_BATCH_{uuid4()}",
            )

        resolved_play = _apple_play("TEST_AppleProjectionTrack_resolved", "201")
        unresolved_play = _apple_play("TEST_AppleProjectionTrack_pending", "202")
        _ = await connector_repo.bulk_insert_connector_plays([
            resolved_play,
            unresolved_play,
        ])
        _ = await connector_repo.bulk_update_resolution(
            [(resolved_play, saved_track.id)], resolved_at=datetime.now(UTC)
        )

        window = await connector_repo.find_resolved_in_window(
            _PLAYED_AT - timedelta(hours=1),
            _PLAYED_AT + timedelta(hours=1),
            user_id=user_id,
        )

        assert [p.connector_track_identifier for p in window] == [
            resolved_play.connector_track_identifier
        ]

    async def test_ledger_rows_carry_entity_id_and_user_id(self, db_session):
        """Tenancy: rows persist the entity's user_id and id, not column defaults."""
        uow = get_unit_of_work(db_session)
        connector_repo = uow.get_connector_play_repository()

        play = _scrobble(track_name="TEST_TenancyTrack", user_id=TEST_USER_ID)
        inserted, _ = await connector_repo.bulk_insert_connector_plays([play])
        assert inserted == 1

        row = (
            await db_session.execute(
                sa.select(DBConnectorPlay).where(DBConnectorPlay.id == play.id)
            )
        ).scalar_one()
        assert row.user_id == TEST_USER_ID


class TestBulkUpdateExclusions:
    async def test_reason_round_trips_by_natural_key(self, db_session):
        """Re-import entities carry fresh ids, so the write must match on the key."""
        uow = get_unit_of_work(db_session)
        connector_repo = uow.get_connector_play_repository()

        stored = _scrobble(track_name="TEST_ExclusionReasonTrack")
        inserted, _ = await connector_repo.bulk_insert_connector_plays([stored])
        assert inserted == 1

        reimported = _scrobble(track_name="TEST_ExclusionReasonTrack")
        assert reimported.id != stored.id

        updated = await connector_repo.bulk_update_exclusions([
            (reimported, "unresolved")
        ])
        assert updated == 1

        row = (
            await db_session.execute(
                sa.select(DBConnectorPlay).where(
                    DBConnectorPlay.connector_track_identifier
                    == stored.connector_track_identifier
                )
            )
        ).scalar_one()
        assert row.exclusion_reason == "unresolved"
        # Explanatory only: the projection's predicate must be untouched.
        assert row.resolved_track_id is None

    async def test_an_already_resolved_row_never_gains_a_reason(self, db_session):
        """The contradiction guard, from the side resolution does not cover.

        A resolved row is inside the canonical projection, so stamping it
        excluded would make it read as both counted and skipped. Older policy
        could resolve a play that current policy excludes, so this is
        reachable — and the row is left alone rather than un-resolved, because
        changing which plays count is not a write-back's call.
        """
        uow = get_unit_of_work(db_session)
        connector_repo = uow.get_connector_play_repository()
        track_repo = uow.get_track_repository()

        saved_track = await track_repo.save_track(
            make_track(
                title="TEST_AlreadyResolvedTrack",
                artist="TEST_WriteBackArtist",
                connector_track_identifiers={},
            )
        )

        play = _scrobble(track_name="TEST_AlreadyResolvedTrack")
        _ = await connector_repo.bulk_insert_connector_plays([play])
        _ = await connector_repo.bulk_update_resolution(
            [(play, saved_track.id)], resolved_at=datetime.now(UTC)
        )

        updated = await connector_repo.bulk_update_exclusions([(play, "incognito")])
        assert updated == 0

        row = (
            await db_session.execute(
                sa.select(DBConnectorPlay).where(
                    DBConnectorPlay.connector_track_identifier
                    == play.connector_track_identifier
                )
            )
        ).scalar_one()
        assert row.resolved_track_id == saved_track.id
        assert row.exclusion_reason is None

    async def test_resolution_clears_a_previously_recorded_reason(self, db_session):
        """A re-import that finally resolves a row must not leave it excluded.

        Otherwise the row reads as both counted and skipped, which is the
        contradiction the reason column exists to prevent.
        """
        uow = get_unit_of_work(db_session)
        connector_repo = uow.get_connector_play_repository()
        track_repo = uow.get_track_repository()

        saved_track = await track_repo.save_track(
            make_track(
                title="TEST_HealedTrack",
                artist="TEST_WriteBackArtist",
                connector_track_identifiers={},
            )
        )

        play = _scrobble(track_name="TEST_HealedTrack")
        _ = await connector_repo.bulk_insert_connector_plays([play])
        _ = await connector_repo.bulk_update_exclusions([(play, "unresolved")])

        _ = await connector_repo.bulk_update_resolution(
            [(play, saved_track.id)], resolved_at=datetime.now(UTC)
        )

        row = (
            await db_session.execute(
                sa.select(DBConnectorPlay).where(
                    DBConnectorPlay.connector_track_identifier
                    == play.connector_track_identifier
                )
            )
        ).scalar_one()
        assert row.resolved_track_id == saved_track.id
        assert row.exclusion_reason is None


class TestClaimUncounted:
    """The plays that should count and don't, those tried longest ago first."""

    _NOW = datetime(2026, 1, 10, tzinfo=UTC)

    async def _store(self, session, *plays: ConnectorTrackPlay, tried: datetime):
        repo = get_unit_of_work(session).get_connector_play_repository()
        await repo.bulk_insert_connector_plays(plays)
        await session.execute(
            sa
            .update(DBConnectorPlay)
            .where(DBConnectorPlay.id.in_([play.id for play in plays]))
            .values(updated_at=tried)
        )
        return repo

    async def _claim(self, repo, *, now: datetime = _NOW, limit: int = 50) -> set[str]:
        claimed = await repo.claim_uncounted(
            user_id=TEST_USER_ID,
            connector_name="lastfm",
            now=now,
            tried_before=now - timedelta(days=1),
            limit=limit,
        )
        return {play.track_name for play in claimed}

    async def test_the_next_run_takes_the_others(self, db_session):
        """With the oldest first by date of play, the first 50 would hold up the rest."""
        plays = [
            evolve(
                _scrobble(
                    track_name=f"T{n:02}", played_at=_PLAYED_AT + timedelta(minutes=n)
                ),
                exclusion_reason="unresolved",
            )
            for n in range(60)
        ]
        repo = await self._store(
            db_session, *plays, tried=self._NOW - timedelta(days=9)
        )

        first = await self._claim(repo)
        soon_after = await self._claim(repo, now=self._NOW + timedelta(minutes=30))
        at_once = await self._claim(repo, now=self._NOW + timedelta(minutes=31))

        assert len(first) == 50
        assert len(soon_after) == 10
        assert first | soon_after == {play.track_name for play in plays}
        assert at_once == set()
        # A day later the first ones are due again, before those tried after them.
        next_day = await self._claim(repo, now=self._NOW + timedelta(days=1, hours=1))
        assert next_day == first

    async def test_the_one_tried_longest_ago_comes_first(self, db_session):
        days = {"A": 3, "B": 9, "C": 6}
        for name, ago in days.items():
            repo = await self._store(
                db_session,
                _scrobble(track_name=name),
                tried=self._NOW - timedelta(days=ago),
            )

        assert await self._claim(repo, limit=2) == {"B", "C"}

    async def test_only_plays_that_a_song_is_missing_for(self, db_session):
        old = self._NOW - timedelta(days=9)
        repo = await self._store(
            db_session,
            evolve(_scrobble(track_name="refused"), exclusion_reason="unresolved"),
            _scrobble(track_name="killed import"),
            evolve(_scrobble(track_name="skipped"), exclusion_reason="too_short"),
            evolve(_scrobble(track_name="another service"), service="spotify"),
            tried=old,
        )
        await self._store(
            db_session,
            evolve(_scrobble(track_name="today"), exclusion_reason="unresolved"),
            tried=self._NOW - timedelta(hours=23),
        )

        assert await self._claim(repo) == {"refused", "killed import"}

    async def test_a_play_with_a_song_is_taken_while_nothing_counts_it(
        self, db_session
    ):
        """Its import stopped between the song and the rebuild of the day."""
        uow = get_unit_of_work(db_session)
        track = await uow.get_track_repository().save_track(
            make_track(connector_track_identifiers={})
        )
        lost, counted, long_ago = (
            evolve(_scrobble(track_name=name), resolved_track_id=track.id)
            for name in ("lost", "counted", "long ago")
        )
        repo = await self._store(
            db_session, lost, counted, tried=self._NOW - timedelta(days=8)
        )
        # The search has an end, so that not each import reads the whole ledger.
        await self._store(db_session, long_ago, tried=self._NOW - timedelta(days=15))
        play = TrackPlay(
            track_id=track.id,
            service="lastfm",
            played_at=counted.played_at,
            user_id=TEST_USER_ID,
        )
        await uow.get_plays_repository().bulk_insert_plays([play])
        await uow.get_plays_repository().bulk_upsert_play_sources([
            PlaySource(
                user_id=TEST_USER_ID,
                track_play_id=play.id,
                connector_play_id=counted.id,
            )
        ])

        assert await self._claim(repo) == {"lost"}

    async def test_another_users_plays_are_not_taken(self, db_session):
        repo = await self._store(
            db_session,
            _scrobble(track_name="mine"),
            tried=self._NOW - timedelta(days=9),
        )
        async with acting_as(db_session, "other-user"):
            await self._store(
                db_session,
                _scrobble(track_name="theirs", user_id="other-user"),
                tried=self._NOW - timedelta(days=9),
            )

        assert await self._claim(repo) == {"mine"}

    async def test_two_imports_at_once_take_different_plays(self, empty_database):
        async with get_system_session() as one, get_system_session() as other:
            await self._store(
                one,
                _scrobble(track_name="A"),
                _scrobble(track_name="B"),
                tried=self._NOW - timedelta(days=9),
            )
            await one.commit()

            first = await self._claim(
                get_unit_of_work(one).get_connector_play_repository(), limit=1
            )
            second = await self._claim(
                get_unit_of_work(other).get_connector_play_repository(), limit=1
            )

        assert first | second == {"A", "B"}
