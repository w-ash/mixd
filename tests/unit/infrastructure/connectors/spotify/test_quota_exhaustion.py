"""Quota-exhaustion surfacing through the Spotify client (PDR-003, v0.11.2).

A 429 whose body carries ``reason: "QUOTA_EXCEEDED"`` is the pooled
developer-account quota emptying out. The classifier already marks it
permanent (no retries) — these tests pin the next link: the client must
RAISE ``ConnectorQuotaExhaustedError`` instead of suppressing the
``HTTPStatusError`` to ``None``, and a multi-chunk batch must abort on the
first quota error rather than keep firing doomed calls. Plain 429s keep
today's suppressed-to-None behavior.
"""

from collections.abc import Callable
import json

import httpx2
import pytest

from src.config.constants import SpotifyConstants
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorInstanceError,
    ConnectorQuotaExhaustedError,
    ServiceUnavailableError,
)
from src.infrastructure.connectors.spotify.client import SpotifyAPIClient


def _make_429(json_body: object = None) -> httpx2.HTTPStatusError:
    request = httpx2.Request("GET", "https://api.spotify.com/v1/tracks")
    content = json.dumps(json_body).encode() if json_body is not None else b""
    response = httpx2.Response(429, content=content, request=request)
    return httpx2.HTTPStatusError("HTTP 429", request=request, response=response)


def _quota_429() -> httpx2.HTTPStatusError:
    return _make_429({"reason": "QUOTA_EXCEEDED"})


class TestClientRaisesOnQuota429:
    async def test_quota_429_raises_the_typed_error(
        self, spotify_client: SpotifyAPIClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _impl(*_args: object) -> None:
            raise _quota_429()

        monkeypatch.setattr(SpotifyAPIClient, "_request_json", _impl)

        with pytest.raises(
            ConnectorQuotaExhaustedError, match="used up its Spotify requests"
        ):
            _ = await spotify_client.search_track("artist:x track:y")

    @pytest.mark.parametrize(
        "json_body",
        [
            pytest.param(None, id="no-body"),
            pytest.param({"reason": "SOMETHING_ELSE"}, id="other-reason"),
        ],
    )
    async def test_another_429_is_no_answer_and_asks_nothing_of_the_user(
        self,
        spotify_client: SpotifyAPIClient,
        monkeypatch: pytest.MonkeyPatch,
        json_body: object,
    ) -> None:
        async def _impl(*_args: object) -> None:
            raise _make_429(json_body)

        monkeypatch.setattr(SpotifyAPIClient, "_request_json", _impl)

        with pytest.raises(ServiceUnavailableError):
            await spotify_client.search_track("artist:x track:y")


class TestBatchAborts:
    """A chunked fetch must stop on the first error that a retry can't help —
    the remaining chunks are doomed identically, and reporting the ids
    "unanswered" would hide it from every caller."""

    @pytest.mark.parametrize(
        ("refusal", "error"),
        [
            (_quota_429, ConnectorQuotaExhaustedError),
            (
                lambda: ConnectorAuthRequiredError("spotify"),
                ConnectorAuthRequiredError,
            ),
            (lambda: ConnectorInstanceError("spotify"), ConnectorInstanceError),
        ],
    )
    async def test_get_tracks_batched_raises_bare_error(
        self,
        spotify_client: SpotifyAPIClient,
        monkeypatch: pytest.MonkeyPatch,
        refusal: Callable[[], Exception],
        error: type[Exception],
    ) -> None:
        # Two chunks' worth of ids: the failure must surface as the bare
        # typed exception (not an ExceptionGroup, not an unanswered set).
        track_ids = [f"id-{i}" for i in range(SpotifyConstants.TRACKS_BATCH_SIZE * 2)]

        async def _impl(*_args: object) -> None:
            raise refusal()

        monkeypatch.setattr(SpotifyAPIClient, "_get_tracks_batch_impl", _impl)

        with pytest.raises(error):
            _ = await spotify_client.get_tracks_batched(track_ids)

    async def test_plain_429_batch_still_degrades_to_unanswered(
        self, spotify_client: SpotifyAPIClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _impl(*_args: object) -> None:
            raise _make_429()

        monkeypatch.setattr(SpotifyAPIClient, "_get_tracks_batch_impl", _impl)

        fetch = await spotify_client.get_tracks_batched(["only-id"])

        assert fetch.tracks == {}
        assert fetch.unanswered == frozenset({"only-id"})
