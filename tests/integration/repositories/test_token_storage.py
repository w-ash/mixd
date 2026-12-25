"""Narrow ``update_extra_data`` and batched ``load_tokens`` reads.

The blind load→mutate→``save_token`` shape rewrites every column, so a
cache write racing a refresh rotation could resurrect a dead refresh token
and kill the rotated grant. ``update_extra_data`` touches ONLY the
``extra_data`` column (plus ``account_name`` when explicitly asked), so
token columns written by a concurrent rotation always survive.

Same standalone-engine posture as ``test_token_refresh_single_flight``:
the storage opens its own short sessions off ``get_session()``, so these
tests point the global engine at the test container per test. Rows commit
for real; each test uses a unique user_id and deletes its row on teardown.
"""

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

from src.infrastructure.connectors._shared.connections import load_connection
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.persistence.repositories.token_refresh_lock import (
    single_flight_token_refresh,
)
from src.infrastructure.persistence.repositories.token_storage import (
    DatabaseTokenStorage,
)

SERVICE = "tidal"

SEED_TOKEN: StoredToken = {
    "access_token": "at-0",
    "refresh_token": "rt-0",
    "token_type": "Bearer",
    "extra_data": {"authorized_at": 1700000000},
}

ROTATED_TOKEN: StoredToken = {
    "access_token": "at-1",
    "refresh_token": "rt-1",
    "token_type": "Bearer",
}


@pytest.fixture
def user_id() -> str:
    return f"ts-user-{uuid4().hex[:12]}"


@pytest.fixture
async def seeded_token(app_database: None, user_id: str) -> AsyncIterator[None]:
    """Seed one stored token; delete the committed row on teardown."""
    storage = DatabaseTokenStorage()
    await storage.save_token(SERVICE, user_id, dict(SEED_TOKEN))
    yield
    await storage.delete_token(SERVICE, user_id)


class TestUpdateExtraData:
    @pytest.mark.usefixtures("seeded_token")
    async def test_merges_updates_and_preserves_token_columns(
        self, user_id: str
    ) -> None:
        """The narrow update merges keys; every token column stays untouched."""
        storage = DatabaseTokenStorage()
        await storage.update_extra_data(SERVICE, user_id, {"favorites_count": 7})

        loaded = await storage.load_token(SERVICE, user_id)
        assert loaded is not None
        assert loaded.get("refresh_token") == "rt-0"
        assert loaded.get("access_token") == "at-0"
        extra = loaded.get("extra_data") or {}
        assert extra.get("favorites_count") == 7
        # Existing keys survive the merge — this is an update, not a replace.
        assert extra.get("authorized_at") == 1700000000

    @pytest.mark.usefixtures("app_database")
    async def test_noop_when_no_row_exists(self, user_id: str) -> None:
        """No stored token: the update writes nothing and creates nothing."""
        storage = DatabaseTokenStorage()
        await storage.update_extra_data(SERVICE, user_id, {"favorites_count": 7})
        assert await storage.load_token(SERVICE, user_id) is None

    @pytest.mark.usefixtures("seeded_token")
    async def test_account_name_updates_alongside_extra_data(
        self, user_id: str
    ) -> None:
        """The optional account_name write shares the same narrow UPDATE."""
        storage = DatabaseTokenStorage()
        await storage.update_extra_data(
            SERVICE, user_id, {"account_id": "acct-9"}, account_name="Wash"
        )

        loaded = await storage.load_token(SERVICE, user_id)
        assert loaded is not None
        assert loaded.get("account_name") == "Wash"
        assert (loaded.get("extra_data") or {}).get("account_id") == "acct-9"
        assert loaded.get("refresh_token") == "rt-0"

    @pytest.mark.usefixtures("seeded_token")
    async def test_concurrent_rotation_and_count_save_keeps_rotated_grant(
        self, user_id: str
    ) -> None:
        """A count save racing a refresh rotation never resurrects rt-0.

        The winner holds the single-flight lock across a simulated refresh
        POST while ``update_extra_data`` fires mid-flight — whatever the
        commit order, the rotated refresh token survives (the old blind
        upsert could write the stale pair back and kill the grant).
        """
        storage = DatabaseTokenStorage()

        async def rotating_flight() -> None:
            async with single_flight_token_refresh(
                SERVICE,
                user_id,
                current_refresh_token="rt-0",
                lock_timeout_seconds=10,
            ) as guard:
                assert guard.rotated_token is None
                await asyncio.sleep(0.2)  # hold the lock across the "POST"
                await guard.save(dict(ROTATED_TOKEN))

        async def count_save() -> None:
            await asyncio.sleep(0.05)  # land mid-flight
            await storage.update_extra_data(SERVICE, user_id, {"favorites_count": 42})

        async with asyncio.TaskGroup() as tg:
            _ = tg.create_task(rotating_flight())
            _ = tg.create_task(count_save())

        loaded = await storage.load_token(SERVICE, user_id)
        assert loaded is not None
        assert loaded.get("refresh_token") == "rt-1"


class TestLoadTokens:
    """One query answers "which of these connectors is this user holding?"."""

    @pytest.mark.usefixtures("seeded_token")
    async def test_returns_a_key_per_requested_service(self, user_id: str) -> None:
        storage = DatabaseTokenStorage()

        tokens = await storage.load_tokens([SERVICE, "spotify"], user_id)

        # Absent is a key mapped to None, not a missing key — the caller judges
        # every service it asked about.
        assert set(tokens) == {SERVICE, "spotify"}
        assert tokens["spotify"] is None
        stored = tokens[SERVICE]
        assert stored is not None
        assert stored.get("access_token") == "at-0"
        assert stored.get("extra_data") == {"authorized_at": 1700000000}

    @pytest.mark.usefixtures("seeded_token")
    async def test_never_reads_another_user_row(self, user_id: str) -> None:
        # Same predicate as load_token: user_id scoping plus the RLS context.
        storage = DatabaseTokenStorage()

        tokens = await storage.load_tokens([SERVICE], f"{user_id}-other")

        assert tokens == {SERVICE: None}

    @pytest.mark.usefixtures("app_database")
    async def test_empty_request_returns_an_empty_mapping(self, user_id: str) -> None:
        storage = DatabaseTokenStorage()

        assert await storage.load_tokens([], user_id) == {}


class TestMarkRejected:
    """A sign-in that the service refused, and one that replaced it."""

    @pytest.mark.usefixtures("seeded_token")
    async def test_it_keeps_the_account_and_forgets_the_tokens(
        self, user_id: str
    ) -> None:
        storage = DatabaseTokenStorage()
        await storage.update_extra_data(SERVICE, user_id, {}, account_name="ash")

        await storage.mark_rejected(SERVICE, user_id, "rt-0")

        stored = await storage.load_token(SERVICE, user_id)
        assert stored is not None
        assert stored.get("account_name") == "ash"
        assert stored.get("extra_data") == {
            "authorized_at": 1700000000,
            "reauth_required": True,
        }
        assert stored.keys().isdisjoint({
            "access_token",
            "refresh_token",
            "session_key",
        })
        # Every later look gives the same answer.
        for _ in range(2):
            verdict = await load_connection(SERVICE, user_id)
            assert (verdict.state, verdict.account_name) == ("reconnect", "ash")

    @pytest.mark.usefixtures("seeded_token")
    async def test_a_newer_sign_in_is_not_touched(self, user_id: str) -> None:
        """A long-lived client can hold a token that the user has replaced."""
        storage = DatabaseTokenStorage()
        await storage.save_token(SERVICE, user_id, dict(ROTATED_TOKEN))

        await storage.mark_rejected(SERVICE, user_id, "rt-0")

        assert (await load_connection(SERVICE, user_id)).state == "usable"

    @pytest.mark.usefixtures("seeded_token")
    async def test_signing_in_again_ends_it(self, user_id: str) -> None:
        storage = DatabaseTokenStorage()
        await storage.mark_rejected(SERVICE, user_id, "rt-0")

        await storage.save_token(SERVICE, user_id, dict(ROTATED_TOKEN))

        assert (await load_connection(SERVICE, user_id)).state == "usable"
