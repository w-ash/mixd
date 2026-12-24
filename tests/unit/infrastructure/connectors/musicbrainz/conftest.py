"""A MusicBrainz client that a canned answer or a handler serves."""

from collections.abc import Callable
import json
from pathlib import Path

import httpx2
import pytest

from src.infrastructure.connectors._shared import rate_limiting
from src.infrastructure.connectors.musicbrainz.client import MusicBrainzAPIClient
from tests.fixtures.connector_transport import recording_client

_FIXTURES = Path(__file__).parent / "fixtures"

type Handler = Callable[[httpx2.Request], httpx2.Response]
type Serve = Callable[
    [dict[str, object] | Handler], tuple[MusicBrainzAPIClient, list[httpx2.Request]]
]


def live(name: str) -> dict[str, object]:
    """A real answer, cut to a few entries."""
    return json.loads((_FIXTURES / f"{name}.json").read_text())


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Serve:
    """Build a client that a handler, or one JSON body, answers."""
    # A fresh limiter keeps the 1 req/s bucket full for the test's one call.
    monkeypatch.setattr(rate_limiting, "_LIMITERS", {})

    def _serve(
        answer: dict[str, object] | Handler,
    ) -> tuple[MusicBrainzAPIClient, list[httpx2.Request]]:
        client = MusicBrainzAPIClient()
        client._client, requests = recording_client(
            answer if callable(answer) else lambda _: httpx2.Response(200, json=answer),
            "https://musicbrainz.org/ws/2",
        )
        return client, requests

    return _serve
