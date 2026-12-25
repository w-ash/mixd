"""Exception-handler mapping tests for the API middleware.

An error that the user or the server's owner can act on reaches the client with
its own status, code and message, instead of the generic handler's opaque 500.
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorInstanceError,
    ConnectorQuotaExhaustedError,
    InvalidConnectorTokenError,
    PlaylistTracksUnavailableError,
    ServiceUnavailableError,
    ToolExecutionError,
)
from src.interface.api.middleware import register_exception_handlers


def _app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/auth-boom/{reason}")
    async def _auth_boom(reason: str) -> None:
        missing = ["read-plays"] if reason == "scope_missing" else []
        raise ConnectorAuthRequiredError(
            "lastfm", reason, label="Last.fm", missing_scopes=missing
        )

    @app.get("/tool-boom")
    async def _tool_boom() -> None:
        raise ToolExecutionError("bad tool args")

    @app.get("/outage-boom")
    async def _outage_boom() -> None:
        raise ServiceUnavailableError("Spotify did not answer.")

    @app.get("/withheld-boom")
    async def _withheld_boom() -> None:
        raise PlaylistTracksUnavailableError("spotify", "Mix")

    @app.get("/quota-boom")
    async def _quota_boom() -> None:
        raise ConnectorQuotaExhaustedError("spotify", label="Spotify")

    @app.get("/instance-boom")
    async def _instance_boom() -> None:
        raise ConnectorInstanceError("apple", label="Apple Music")

    @app.get("/token-boom")
    async def _token_boom() -> None:
        raise InvalidConnectorTokenError("Discogs rejected that personal access token")

    return app


class TestConnectorSignInHandler:
    """The user has to act at the service, so it is a 409 and never a 500."""

    @pytest.mark.parametrize(
        ("reason", "code", "missing"),
        [
            ("not_connected", "CONNECTOR_NOT_CONNECTED", []),
            ("reconnect", "CONNECTOR_RECONNECT", []),
            ("scope_missing", "CONNECTOR_SCOPE_MISSING", ["read-plays"]),
        ],
    )
    def test_each_reason_has_its_own_code(self, reason, code, missing):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get(f"/auth-boom/{reason}")

        assert resp.status_code == 409
        error = resp.json()["error"]
        assert error["code"] == code
        assert "Last.fm" in error["message"]
        assert error["details"] == {"connector": "lastfm", "missing_scopes": missing}


class TestServiceRefusalHandlers:
    """Nothing that the user can sign in to would help with these."""

    @pytest.mark.parametrize(
        ("path", "status", "code", "names"),
        [
            ("/token-boom", 400, "CONNECTOR_INVALID_TOKEN", "Discogs"),
            ("/quota-boom", 503, "CONNECTOR_QUOTA_EXHAUSTED", "Spotify"),
            ("/instance-boom", 503, "CONNECTOR_INSTANCE_FAULT", "Apple Music"),
        ],
    )
    def test_each_refusal_has_its_own_code(self, path, status, code, names):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get(path)

        assert resp.status_code == status
        error = resp.json()["error"]
        assert error["code"] == code
        assert names in error["message"]


class TestServiceAnswerHandlers:
    """A service that gives no data is a stated reason, not an opaque 500."""

    @pytest.mark.parametrize(
        ("path", "status", "code", "message"),
        [
            ("/outage-boom", 503, "SERVICE_UNAVAILABLE", "Spotify did not answer."),
            (
                "/withheld-boom",
                422,
                "PLAYLIST_TRACKS_UNAVAILABLE",
                "spotify does not show the tracks of 'Mix' to your account",
            ),
        ],
    )
    def test_maps_to_its_own_code(self, path, status, code, message):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get(path)

        assert resp.status_code == status
        error = resp.json()["error"]
        assert (error["code"], error["message"]) == (code, message)


class TestToolExecutionErrorHandler:
    """Confirm-time ToolExecutionError (pre-stream) → 422, not an opaque 500 (R6)."""

    def test_maps_to_422_with_matching_sse_code(self):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get("/tool-boom")

        assert resp.status_code == 422
        # Same code string the SSE path emits, so the frontend handles one code.
        assert resp.json()["error"]["code"] == "TOOL_EXECUTION_ERROR"
