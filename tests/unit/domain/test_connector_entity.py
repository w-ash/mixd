"""``judge_connection``, the one rule that says whether a stored sign-in works,
and the state of the card that follows from it.
"""

import pytest

from src.domain.entities.connector import (
    Connection,
    ConnectionState,
    ConnectorAuthMethod,
    ConnectorStatus,
    ConnectorStatusState,
    StoredSignIn,
    judge_connection,
)

_NOW = 1_800_000_000


class TestJudgeConnection:
    @pytest.mark.parametrize(
        ("sign_in", "state"),
        [
            (None, "not_connected"),
            (StoredSignIn(), "usable"),
            (StoredSignIn(ends_at=_NOW + 1), "usable"),
            (StoredSignIn(ends_at=_NOW), "reconnect"),
            # The service decides whether a refresh still works, not the clock.
            (StoredSignIn(ends_at=_NOW - 1, renewable=True), "usable"),
            (StoredSignIn(ends_at=_NOW + 1, rejected=True), "reconnect"),
            (StoredSignIn(renewable=True, rejected=True), "reconnect"),
        ],
    )
    def test_dead_is_refused_or_ended_with_nothing_to_renew_it(
        self, sign_in: StoredSignIn | None, state: ConnectionState
    ) -> None:
        assert judge_connection(sign_in, now=_NOW).state == state

    def test_a_missing_permission_is_named(self) -> None:
        verdict = judge_connection(
            StoredSignIn(scopes=frozenset({"likes"})),
            needs={"likes", "plays"},
            now=_NOW,
        )

        assert verdict.state == "scope_missing"
        assert verdict.missing_scopes == {"plays"}
        assert not verdict.usable

    def test_a_dead_sign_in_is_not_a_missing_permission(self) -> None:
        """One sign-in fixes both, and only the first says what is wrong."""
        dead = StoredSignIn(
            rejected=True, account_name="ash", country="us", ends_at=_NOW + 1
        )

        assert judge_connection(dead, needs={"plays"}, now=_NOW) == Connection(
            state="reconnect", account_name="ash", country="us"
        )

    def test_a_working_sign_in_says_whose_it_is_and_when_it_ends(self) -> None:
        sign_in = StoredSignIn(
            account_name="ash", account_id="a1", country="us", ends_at=_NOW + 60
        )

        assert judge_connection(sign_in, now=_NOW) == Connection(
            state="usable",
            account_name="ash",
            account_id="a1",
            country="us",
            ends_at=_NOW + 60,
        )


class TestCardState:
    @pytest.mark.parametrize(
        ("auth_method", "connection", "card"),
        [
            ("oauth", "usable", "connected"),
            ("oauth", "not_connected", "disconnected"),
            ("oauth", "reconnect", "needs_reauth"),
            # It concerns one feature, which asks for it in its own place.
            ("oauth", "scope_missing", "connected"),
            ("none", "not_connected", "public_api"),
            ("coming_soon", "not_connected", "coming_soon"),
        ],
    )
    def test_the_card_follows_the_verdict(
        self,
        auth_method: ConnectorAuthMethod,
        connection: ConnectionState,
        card: ConnectorStatusState,
    ) -> None:
        status = ConnectorStatus("svc", auth_method, Connection(state=connection))

        assert status.state == card
