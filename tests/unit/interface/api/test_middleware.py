"""Exception-handler mapping tests for the API middleware.

Pins that a ``SpotifyAuthRequiredError`` (a ``DomainError``) surfaces as a clean
409 carrying the connect hint, instead of falling through to the generic
``Exception`` handler as an opaque 500 — the gap before a dedicated handler was
registered for synchronous (non-SSE) Spotify routes. Same coverage for
``AppleMusicAuthRequiredError`` (v0.11.0) — a dead MUT surfacing through any
route must yield the same actionable 409 shape, not a 500.
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.domain.exceptions import (
    AppleMusicAuthRequiredError,
    DiscogsAuthRequiredError,
    DiscogsInvalidTokenError,
    PlaylistTracksUnavailableError,
    ServiceUnavailableError,
    SpotifyAuthRequiredError,
    SpotifyQuotaExhaustedError,
    ToolExecutionError,
)
from src.interface.api.middleware import register_exception_handlers


def _app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/boom")
    async def _boom() -> None:
        raise SpotifyAuthRequiredError

    @app.get("/apple-boom")
    async def _apple_boom() -> None:
        raise AppleMusicAuthRequiredError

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
        raise SpotifyQuotaExhaustedError

    @app.get("/discogs-boom")
    async def _discogs_boom() -> None:
        raise DiscogsAuthRequiredError

    @app.get("/discogs-token-boom")
    async def _discogs_token_boom() -> None:
        raise DiscogsInvalidTokenError("Discogs rejected that personal access token")

    return app


class TestSpotifyAuthRequiredHandler:
    def test_maps_to_409_with_connect_hint(self):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get("/boom")

        assert resp.status_code == 409
        body = resp.json()
        assert body["error"]["code"] == "SPOTIFY_AUTH_REQUIRED"
        assert "connect" in body["error"]["message"].lower()


class TestAppleMusicAuthRequiredHandler:
    def test_maps_to_409_with_reauth_hint(self):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get("/apple-boom")

        assert resp.status_code == 409
        body = resp.json()
        assert body["error"]["code"] == "APPLE_MUSIC_AUTH_REQUIRED"
        assert "apple music" in body["error"]["message"].lower()


class TestDiscogsAuthRequiredHandler:
    """A missing/revoked Discogs personal access token (v0.11.1) is a user-
    resolvable precondition — same actionable 409 shape as its auth peers."""

    def test_maps_to_409_with_connect_hint(self):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get("/discogs-boom")

        assert resp.status_code == 409
        body = resp.json()
        assert body["error"]["code"] == "DISCOGS_AUTH_REQUIRED"
        assert "connect" in body["error"]["message"].lower()


class TestDiscogsInvalidTokenHandler:
    """A connect-time token rejection (PUT /connectors/discogs/token) is a 400
    the token form renders inline — the subclass handler must win over the
    parent's 409 DISCOGS_AUTH_REQUIRED."""

    def test_maps_to_400_with_distinct_code(self):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get("/discogs-token-boom")

        assert resp.status_code == 400
        body = resp.json()
        assert body["error"]["code"] == "DISCOGS_INVALID_TOKEN"
        assert "rejected" in body["error"]["message"].lower()


class TestSpotifyQuotaExhaustedHandler:
    """PDR-003 quota exhaustion (v0.11.2): a pooled developer-account outage,
    not a caller fault — 503 with its own code, distinct from the 409
    auth-required family whose remedy (reconnect) does not apply here."""

    def test_maps_to_503_with_distinct_code(self):
        client = TestClient(_app(), raise_server_exceptions=False)
        resp = client.get("/quota-boom")

        assert resp.status_code == 503
        body = resp.json()
        assert body["error"]["code"] == "SPOTIFY_QUOTA_EXHAUSTED"
        assert "quota" in body["error"]["message"].lower()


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
