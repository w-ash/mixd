"""Tests for the FastAPI dependencies: who asks, and may this sync start.

The verdict on a stored sign-in itself is tested over every connector in
``tests/integration/test_connector_contracts.py``.
"""

from collections.abc import Collection, Mapping
import subprocess
import sys

import pytest
from starlette.requests import Request

from src.application.use_cases._shared.sync_targets import sync_targets
from src.config.constants import BusinessLimits
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
)
from src.infrastructure.connectors._shared import connections as connections_module
from src.interface.api.deps import (
    get_current_user_id,
    require_sync_target_access,
    sync_target_access,
)


def _make_request(scope_extras: dict | None = None) -> Request:
    """Build a minimal Starlette Request with the given scope additions."""
    scope = {"type": "http", "method": "GET", "path": "/", "headers": []}
    if scope_extras:
        scope.update(scope_extras)
    return Request(scope)


class TestGetCurrentUserId:
    """Extracting user ID from Neon Auth JWT claims on the request scope."""

    def test_returns_sub_from_auth_claims(self):
        request = _make_request({
            "auth_user": {"sub": "usr_abc123", "email": "a@b.com"}
        })
        assert get_current_user_id(request) == "usr_abc123"

    def test_returns_default_when_no_auth_user_in_scope(self):
        request = _make_request()
        assert get_current_user_id(request) == BusinessLimits.DEFAULT_USER_ID

    def test_returns_default_when_claims_lack_sub(self):
        request = _make_request({"auth_user": {"email": "a@b.com"}})
        assert get_current_user_id(request) == BusinessLimits.DEFAULT_USER_ID


class _RecordingTokenStorage:
    """Holds no sign-in; records how it was asked."""

    def __init__(self) -> None:
        self.batch_calls: list[tuple[tuple[str, ...], str]] = []
        self.single_calls: list[tuple[str, str]] = []

    async def load_token(self, service: str, user_id: str) -> None:
        self.single_calls.append((service, user_id))

    async def load_tokens(
        self, services: Collection[str], user_id: str
    ) -> Mapping[str, None]:
        self.batch_calls.append((tuple(services), user_id))
        return dict.fromkeys(services)


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> _RecordingTokenStorage:
    recorder = _RecordingTokenStorage()
    monkeypatch.setattr(connections_module, "get_token_storage", lambda: recorder)
    return recorder


class TestSyncTargetAccess:
    async def test_all_targets_are_judged_from_one_read(
        self, storage: _RecordingTokenStorage
    ) -> None:
        """This runs on every visit to the Sync page."""
        access = await sync_target_access("usr-1")

        assert storage.single_calls == []
        assert storage.batch_calls == [(("apple", "lastfm", "spotify"), "usr-1")]
        assert {target: verdict.state for target, verdict in access.items()} == (
            dict.fromkeys(sync_targets(), "not_connected")
        )


class TestRequireSyncTargetAccess:
    async def test_the_refusal_names_the_connector_to_connect(
        self, storage: _RecordingTokenStorage
    ) -> None:
        with pytest.raises(ConnectorAuthRequiredError) as excinfo:
            await require_sync_target_access(sync_targets()["apple:plays"], "usr-1")

        assert (excinfo.value.service, excinfo.value.reason) == (
            "apple",
            "not_connected",
        )
        assert "Apple Music" in str(excinfo.value)
        assert storage.single_calls == [("apple", "usr-1")]


def test_the_response_schemas_do_not_pull_in_fastapi() -> None:
    """They name the verdict type, which must not live behind FastAPI."""
    # A subprocess, because the suite has already imported the whole app.
    probe = (
        "import importlib, sys;"
        "importlib.import_module('src.interface.api.schemas.schedules');"
        "print('fastapi' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False"
