"""The token store: narrow writes, batched reads, and sign-ins held in memory.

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
from src.infrastructure.persistence.repositories import token_storage
from src.infrastructure.persistence.repositories.token_refresh_lock import (
    single_flight_token_refresh,
)
from src.infrastructure.persistence.repositories.token_storage import (
    DatabaseTokenStorage,
    HeldTokenStorage,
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


RENEWED: StoredToken = {"access_token": "at-1", "refresh_token": "rt-0"}


class TestRenewToken:
    """A refresh takes a moment, and the user can disconnect in the meantime."""

    @pytest.mark.usefixtures("seeded_token")
    async def test_the_sign_in_that_was_refreshed_is_replaced(self, user_id: str):
        storage = DatabaseTokenStorage()

        kept = await storage.renew_token(
            SERVICE, user_id, RENEWED, refreshed_with="rt-0"
        )

        stored = await storage.load_token(SERVICE, user_id)
        assert (kept, stored and stored.get("access_token")) == (True, "at-1")

    @pytest.mark.usefixtures("seeded_token")
    async def test_a_sign_in_that_was_removed_stays_removed(self, user_id: str):
        storage = DatabaseTokenStorage()
        await storage.delete_token(SERVICE, user_id)

        kept = await storage.renew_token(
            SERVICE, user_id, RENEWED, refreshed_with="rt-0"
        )

        assert (kept, await storage.load_token(SERVICE, user_id)) == (False, None)

    @pytest.mark.usefixtures("seeded_token")
    async def test_a_newer_sign_in_stays(self, user_id: str):
        storage = DatabaseTokenStorage()
        await storage.save_token(SERVICE, user_id, dict(ROTATED_TOKEN))

        kept = await storage.renew_token(
            SERVICE,
            user_id,
            {"access_token": "at-old", "refresh_token": "rt-0"},
            refreshed_with="rt-0",
        )

        stored = await storage.load_token(SERVICE, user_id)
        assert (kept, stored and stored.get("access_token")) == (False, "at-1")

    @pytest.mark.parametrize(
        ("signed_in_at", "kept"), [(1700000000, True), (1600000000, False)]
    )
    @pytest.mark.usefixtures("seeded_token")
    async def test_a_refusal_of_a_second_refresh_does_not_undo_the_first(
        self, user_id: str, signed_in_at: int, kept: bool
    ):
        """Two tabs refresh at once, and the refusal is stored first.

        A renewal of an earlier sign-in still changes nothing.
        """
        storage = DatabaseTokenStorage()
        await storage.mark_rejected(SERVICE, user_id, "rt-0")
        renewed = {**RENEWED, "extra_data": {"authorized_at": signed_in_at}}

        assert kept == await storage.renew_token(
            SERVICE, user_id, renewed, refreshed_with="rt-0"
        )

        state = (await load_connection(SERVICE, user_id)).state
        assert state == ("usable" if kept else "reconnect")


class TestHeldSignIns:
    """A tab that is open must not read the token table every few seconds."""

    @pytest.fixture
    def clock(self, monkeypatch: pytest.MonkeyPatch) -> list[float]:
        now = [1000.0]
        monkeypatch.setattr(token_storage, "_clock", lambda: now[0])
        return now

    @pytest.fixture
    def reads(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """The user of each read of the table."""
        real = DatabaseTokenStorage.load_with_session
        reads: list[str] = []

        async def read(self, session, service, owner):
            reads.append(owner)
            return await real(self, session, service, owner)

        monkeypatch.setattr(DatabaseTokenStorage, "load_with_session", read)
        return reads

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_the_second_read_comes_from_memory(
        self, user_id: str, reads: list[str]
    ):
        held = HeldTokenStorage()
        first = await held.load_token(SERVICE, user_id)

        # Each request has its own storage object.
        assert await HeldTokenStorage().load_token(SERVICE, user_id) == first
        assert first is not None
        assert first.get("access_token") == "at-0"
        assert reads == [user_id]

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_a_disconnect_counts_at_the_next_read(self, user_id: str):
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)

        await DatabaseTokenStorage().delete_token(SERVICE, user_id)

        assert await held.load_token(SERVICE, user_id) is None

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_a_new_sign_in_counts_at_the_next_read(self, user_id: str):
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)

        await DatabaseTokenStorage().save_token(SERVICE, user_id, dict(ROTATED_TOKEN))

        token = await held.load_token(SERVICE, user_id)
        assert token is not None
        assert token.get("access_token") == "at-1"

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_a_refused_sign_in_counts_at_the_next_read(self, user_id: str):
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)

        await DatabaseTokenStorage().mark_rejected(SERVICE, user_id, "rt-0")

        token = await held.load_token(SERVICE, user_id)
        assert token is not None
        assert "access_token" not in token

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_a_renewed_sign_in_counts_at_the_next_read(self, user_id: str):
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)

        _ = await DatabaseTokenStorage().renew_token(
            SERVICE, user_id, RENEWED, refreshed_with="rt-0"
        )

        token = await held.load_token(SERVICE, user_id)
        assert token is not None
        assert token.get("access_token") == "at-1"

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_an_account_name_counts_at_the_next_read(self, user_id: str):
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)

        await DatabaseTokenStorage().update_extra_data(
            SERVICE, user_id, {}, account_name="ash"
        )

        token = await held.load_token(SERVICE, user_id)
        assert token is not None
        assert token.get("account_name") == "ash"

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_a_sign_in_that_was_replaced_is_not_held_after_its_refusal(
        self, user_id: str, monkeypatch: pytest.MonkeyPatch
    ):
        """Another process has replaced it, so this one learns it from the refusal."""
        storage = DatabaseTokenStorage()
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)
        with monkeypatch.context() as other_process:
            other_process.setattr(token_storage, "count_write", lambda *_: None)
            await storage.save_token(SERVICE, user_id, dict(ROTATED_TOKEN))

        await storage.mark_rejected(SERVICE, user_id, "rt-0")

        token = await held.load_token(SERVICE, user_id)
        assert token is not None
        assert token.get("access_token") == "at-1"

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_a_disconnect_while_the_table_is_read_is_not_missed(
        self, user_id: str, monkeypatch: pytest.MonkeyPatch
    ):
        """The read gives the old sign-in, and may not be kept."""
        real = DatabaseTokenStorage.load_with_session
        plain = DatabaseTokenStorage()

        async def read_then_disconnect(self, session, service, owner):
            token = await real(self, session, service, owner)
            monkeypatch.setattr(DatabaseTokenStorage, "load_with_session", real)
            await plain.delete_token(service, owner)
            return token

        monkeypatch.setattr(
            DatabaseTokenStorage, "load_with_session", read_then_disconnect
        )
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)

        assert await held.load_token(SERVICE, user_id) is None

    @pytest.mark.usefixtures("seeded_token")
    async def test_a_sign_in_is_read_again_after_a_while(
        self, user_id: str, clock: list[float], reads: list[str]
    ):
        """Another process can have changed it: the CLI has no way to say so."""
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)
        clock[0] += 50 * 60 - 1
        _ = await held.load_token(SERVICE, user_id)
        assert reads == [user_id]

        clock[0] += 1
        _ = await held.load_token(SERVICE, user_id)

        assert reads == [user_id, user_id]

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_no_user_gets_the_sign_in_of_another(self, user_id: str):
        held = HeldTokenStorage()
        _ = await held.load_token(SERVICE, user_id)

        assert await held.load_token(SERVICE, f"{user_id}-2") is None
        assert await held.load_token("spotify", user_id) is None

    @pytest.mark.usefixtures("seeded_token", "clock")
    async def test_only_so_many_are_held(
        self, user_id: str, reads: list[str], monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(token_storage, "MOST_HELD", 1)
        storage = DatabaseTokenStorage()
        second = f"{user_id}-2"
        await storage.save_token(SERVICE, second, dict(SEED_TOKEN))
        held = HeldTokenStorage()

        for owner in (user_id, second, user_id):
            _ = await held.load_token(SERVICE, owner)
        await storage.delete_token(SERVICE, second)

        assert reads == [user_id, second, user_id]
