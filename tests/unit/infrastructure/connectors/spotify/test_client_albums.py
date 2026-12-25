"""GET /albums?ids= through the shared chunk helper.

The bodies are written from the documented full-album shape; they are not
captures.
"""

from collections.abc import Callable

import httpx2
import pytest

from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorQuotaExhaustedError,
)
from src.infrastructure.connectors._shared import rate_limiting
from src.infrastructure.connectors.spotify.client import SpotifyAPIClient
from tests.fixtures.connector_transport import recording_client

type Handler = Callable[[httpx2.Request], httpx2.Response]
type Serve = Callable[[Handler], tuple[SpotifyAPIClient, list[httpx2.Request]]]


@pytest.fixture
def serve(spotify_client: SpotifyAPIClient, monkeypatch: pytest.MonkeyPatch) -> Serve:
    """Put a handler behind the client's real request path."""
    monkeypatch.setattr(rate_limiting, "_LIMITERS", {})

    def _serve(handler: Handler) -> tuple[SpotifyAPIClient, list[httpx2.Request]]:
        spotify_client._client, requests = recording_client(
            handler, "https://api.spotify.com/v1"
        )
        return spotify_client, requests

    return _serve


def _tracks(first: int, last: int) -> list[dict[str, object]]:
    return [
        {"id": f"t{number}", "disc_number": 1, "track_number": number}
        for number in range(first, last + 1)
    ]


def _album(album_id: str, **fields: object) -> dict[str, object]:
    return {"id": album_id, "name": f"Album {album_id}", **fields}


def _echo(request: httpx2.Request) -> httpx2.Response:
    ids = request.url.params["ids"].split(",")
    return httpx2.Response(200, json={"albums": [_album(i) for i in ids]})


class TestGetAlbumsBatched:
    async def test_twenty_ids_go_in_each_request(self, serve: Serve):
        client, requests = serve(_echo)
        ids = [f"al{number}" for number in range(45)]

        fetch = await client.get_albums_batched(ids)

        assert {request.url.path for request in requests} == {"/v1/albums"}
        assert sorted(len(r.url.params["ids"].split(",")) for r in requests) == [
            5,
            20,
            20,
        ]
        assert set(fetch.found) == set(ids)
        assert fetch.unanswered == frozenset()

    async def test_an_album_carries_what_only_the_full_object_states(
        self, serve: Serve
    ):
        body = _album(
            "al-1",
            artists=[{"id": "ar-1", "name": "Moderat"}],
            images=[{"url": "https://i.scdn.co/image/1", "width": 640, "height": 640}],
            external_ids={"upc": "880319463921"},
            tracks={
                "items": [{"id": "t1", "disc_number": 2, "track_number": 3}],
                "next": None,
            },
        )
        client, _ = serve(lambda _: httpx2.Response(200, json={"albums": [body]}))

        album = (await client.get_albums_batched(["al-1"])).found["al-1"]

        assert album.external_ids.upc == "880319463921"
        assert album.images[0]["url"] == "https://i.scdn.co/image/1"
        assert [(artist.id, artist.name) for artist in album.artists] == [
            ("ar-1", "Moderat")
        ]
        (track,) = album.tracks.items
        assert (track.id, track.disc_number, track.track_number) == ("t1", 2, 3)

    async def test_a_dead_id_is_absent_and_a_failed_request_is_unanswered(
        self, serve: Serve
    ):
        def handler(request: httpx2.Request) -> httpx2.Response:
            if request.url.params["ids"].startswith("al0,"):
                return httpx2.Response(500)
            return httpx2.Response(200, json={"albums": [None, _album("al21")]})

        client, _ = serve(handler)
        ids = [f"al{number}" for number in range(22)]

        fetch = await client.get_albums_batched(ids)

        assert set(fetch.found) == {"al21"}
        assert fetch.unanswered == frozenset(ids[:20])

    async def test_a_repeated_id_is_asked_for_once(self, serve: Serve):
        client, requests = serve(_echo)

        fetch = await client.get_albums_batched(["al-1", "al-2", "al-1"])

        assert [request.url.params["ids"] for request in requests] == ["al-1,al-2"]
        assert set(fetch.found) == {"al-1", "al-2"}

    async def test_an_exhausted_quota_aborts_the_batch(self, serve: Serve):
        client, _ = serve(
            lambda _: httpx2.Response(429, json={"reason": "QUOTA_EXCEEDED"})
        )

        with pytest.raises(ConnectorQuotaExhaustedError):
            _ = await client.get_albums_batched(["al-1"])


class TestLongTrackLists:
    """The endpoint cuts an album's tracks at 50."""

    NEXT = "https://api.spotify.com/v1/albums/box/tracks?offset={}&limit=50"

    async def test_every_later_page_joins_the_album(self, serve: Serve):
        def handler(request: httpx2.Request) -> httpx2.Response:
            match request.url.params.get("offset"):
                case None:
                    page = {"items": _tracks(1, 50), "next": self.NEXT.format(50)}
                    album = _album("box", tracks=page)
                    return httpx2.Response(200, json={"albums": [album]})
                case "50":
                    page = {"items": _tracks(51, 100), "next": self.NEXT.format(100)}
                    return httpx2.Response(200, json=page)
                case _:
                    page = {"items": _tracks(101, 107), "next": None}
                    return httpx2.Response(200, json=page)

        client, requests = serve(handler)

        album = (await client.get_albums_batched(["box"])).found["box"]

        assert [track.track_number for track in album.tracks.items] == list(
            range(1, 108)
        )
        assert album.tracks.next is None
        assert len(requests) == 3

    async def test_a_dead_sign_in_is_no_lost_page(self, serve: Serve):
        """The user has to act: every further album would fail in the same way."""

        def handler(request: httpx2.Request) -> httpx2.Response:
            if "offset" in request.url.params:
                raise ConnectorAuthRequiredError("spotify", "reconnect")
            page = {"items": _tracks(1, 50), "next": self.NEXT.format(50)}
            return httpx2.Response(200, json={"albums": [_album("box", tracks=page)]})

        client, _ = serve(handler)

        with pytest.raises(ConnectorAuthRequiredError):
            await client.get_albums_batched(["box"])

    @pytest.mark.parametrize(
        "lost_page",
        [
            httpx2.Response(500),
            httpx2.Response(200, json={"items": "not a list"}),
        ],
        ids=["failed", "unreadable"],
    )
    async def test_an_album_with_a_lost_page_is_unanswered(
        self, serve: Serve, lost_page: httpx2.Response
    ):
        def handler(request: httpx2.Request) -> httpx2.Response:
            if "offset" in request.url.params:
                return lost_page
            page = {"items": _tracks(1, 50), "next": self.NEXT.format(50)}
            box = _album("box", tracks=page)
            return httpx2.Response(200, json={"albums": [box, _album("al-2")]})

        client, _ = serve(handler)

        fetch = await client.get_albums_batched(["box", "al-2"])

        assert fetch.unanswered == {"box"}
        assert set(fetch.found) == {"al-2"}
