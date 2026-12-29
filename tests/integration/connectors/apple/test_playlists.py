"""Apple Music's playlists at the transport boundary: what only Apple does.

The contract suite covers what is the same on every service.
"""

import asyncio
from collections.abc import Callable
import json

import httpx2
import pytest

from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    PlaylistAccessRefusedError,
    ServiceUnavailableError,
)
from src.domain.playlist.edits import SongsAdded
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.apple.connector import AppleMusicConnector
from tests.fixtures.connector_transport import FakeTokenStorage
from tests.fixtures.service_playlists import SERVICE_PLAYLISTS, RemotePlaylists

PLAYLIST = "/v1/me/library/playlists/p.1"


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses that the code asked for. None of them takes any time."""
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return pauses


def _apple(remote: RemotePlaylists) -> AppleMusicConnector:
    connector = SERVICE_PLAYLISTS["apple"](remote)
    assert isinstance(connector, AppleMusicConnector)
    return connector


def _answering(
    handler: Callable[[httpx2.Request], httpx2.Response | None],
    remote: RemotePlaylists | None = None,
) -> AppleMusicConnector:
    """The connector over the account, where ``handler`` answers first."""
    connector = _apple(remote or RemotePlaylists())
    account = connector.client._client._transport
    assert isinstance(account, httpx2.MockTransport)
    connector.client._client = httpx2.AsyncClient(
        base_url="https://api.music.apple.com",
        transport=httpx2.MockTransport(
            lambda request: handler(request) or account.handler(request)
        ),
    )
    return connector


def _playlist(**attributes: object) -> httpx2.Response:
    known = {"name": "Mix", "canEdit": True, "hasCatalog": False}
    data = [
        {"id": "p.1", "type": "library-playlists", "attributes": known | attributes}
    ]
    return httpx2.Response(200, json={"data": data})


class TestReading:
    async def test_an_entry_that_is_no_catalog_song_keeps_its_place(self):
        """A file of the user's own. Its library id must never go out as Apple's."""
        connector = _apple(RemotePlaylists({"p.1": ["1", "i.own", "2"]}))

        playlist = await connector.get_playlist("p.1")

        own = playlist.items[1]
        assert (own.connector_track_identifier, own.position) == ("i.own", 1)
        assert (own.title, own.artists) == ("Song i.own", ("Radiohead",))
        assert own.payload is None
        assert playlist.track_count == 3

    async def test_a_song_that_left_the_catalog_is_what_the_entry_says(self):
        remote = RemotePlaylists({"p.1": ["1", "2"]}, gone=frozenset({"2"}))
        connector = _apple(remote)

        _, left = (await connector.get_playlist("p.1")).items
        song = connector.convert_track_to_connector(left.payload)

        assert (song.connector_track_identifier, song.title) == ("2", "Song 2")
        assert song.isrc is None

    async def test_a_playlist_that_answers_404_for_its_songs_isnt_empty(self):
        """Else a pull would empty mixd's copy."""
        playlist = await _apple(RemotePlaylists({"p.1": []})).get_playlist("p.1")

        assert playlist.tracks_known is False
        assert playlist.track_count is None

    async def test_a_playlist_that_was_just_created_is_empty(self):
        """It answers 404 too, and there mixd knows why."""
        connector = _apple(RemotePlaylists())

        made = await connector.create_playlist("Mix", "")
        playlist = await connector.get_playlist(made.connector_playlist_identifier)

        assert (playlist.tracks_known, playlist.track_count) == (True, 0)

    async def test_fewer_entries_than_apple_counts_are_no_playlist(self):
        own = {"id": "i.1", "type": "library-songs", "attributes": {"name": "Demo"}}
        short = httpx2.Response(200, json={"data": [own], "meta": {"total": 3}})

        def answer(request: httpx2.Request) -> httpx2.Response:
            return _playlist() if request.url.path == PLAYLIST else short

        with pytest.raises(ServiceUnavailableError, match="only a part"):
            await _answering(answer).get_playlist("p.1")

    async def test_a_playlist_that_is_gone_is_refused(self):
        with pytest.raises(PlaylistAccessRefusedError, match="does not exist"):
            await _apple(RemotePlaylists()).get_playlist("p.9")

    @pytest.mark.parametrize(
        "second",
        [
            pytest.param(httpx2.Response(500), id="no answer"),
            pytest.param(httpx2.Response(200, json={"data": []}), id="an empty page"),
        ],
    )
    async def test_a_part_of_a_playlist_is_no_playlist(self, second: httpx2.Response):
        """The songs behind it would count as taken out."""
        own = {"id": "i.1", "type": "library-songs", "attributes": {"name": "Demo"}}
        first = httpx2.Response(
            200, json={"data": [own], "next": f"{PLAYLIST}/tracks?offset=1"}
        )

        def answer(request: httpx2.Request) -> httpx2.Response:
            if request.url.path == PLAYLIST:
                return _playlist()
            return second if "offset" in request.url.params else first

        with pytest.raises(ServiceUnavailableError, match=r"only a part of .* 'Mix'"):
            await _answering(answer).get_playlist("p.1")

    async def test_a_catalog_without_an_answer_gives_no_songs(self):
        """Without their ISRCs they would be matched by name, for good."""

        def answer(request: httpx2.Request) -> httpx2.Response | None:
            return httpx2.Response(500) if "catalog" in request.url.path else None

        connector = _answering(answer, RemotePlaylists({"p.1": ["1"]}))

        with pytest.raises(ServiceUnavailableError):
            await connector.get_playlist("p.1")

    async def test_a_listing_says_which_playlists_take_songs(self):
        def answer(_: httpx2.Request) -> httpx2.Response:
            return _playlist(
                canEdit=False,
                description={"standard": "For the road"},
                artwork={"url": "https://i.example/{w}x{h}bb.jpg"},
            )

        [listed] = await _answering(answer).fetch_user_playlists()

        assert listed.can_add is False
        assert listed.description == "For the road"
        assert listed.cover_url == "https://i.example/640x640bb.jpg"


class TestWaiting:
    """A run that reads the playlist before Apple shows the songs adds them again."""

    async def test_an_add_ends_when_the_songs_show(self, slept: list[float]):
        remote = RemotePlaylists({"p.1": ["0"]}, late=3)

        result = await _apple(remote).add_songs("p.1", ["1", "2"])

        assert result == SongsAdded(2)
        assert slept == [1, 2, 4]

    async def test_songs_that_dont_show_for_a_minute_are_an_error(
        self, slept: list[float]
    ):
        remote = RemotePlaylists({"p.1": ["0"]}, late=99)

        result = await _apple(remote).add_songs("p.1", ["1", "2"])

        assert result.added == 2
        assert "it doesn't show 2 of them yet" in (result.error or "")
        assert sum(slept) == 60
        assert remote.writes == ["add"]

    @pytest.mark.usefixtures("slept")
    async def test_what_went_before_a_refusal_is_waited_for_too(self):
        remote = RemotePlaylists({"p.1": ["0"]}, late=99, refused=frozenset({2}))

        result = await _apple(remote).add_songs("p.1", [str(n) for n in range(130)])

        assert result.added == 100
        assert result.error is not None
        assert "error (400), and it doesn't show 100 of them yet" in result.error


class TestWriting:
    async def test_nothing_is_sent_while_apple_doesnt_say_what_is_there(self):
        """Nobody could tell afterwards whether the songs arrived."""
        asked: list[str] = []

        def answer(request: httpx2.Request) -> httpx2.Response:
            asked.append(request.method)
            return httpx2.Response(500)

        result = await _answering(answer).add_songs("p.1", ["1"])

        assert (result.added, result.may_be_there) == (0, 0)
        assert result.error is not None
        assert "POST" not in asked

    async def test_a_create_says_name_and_description(self):
        bodies: list[object] = []

        def answer(request: httpx2.Request) -> httpx2.Response:
            bodies.append(json.loads(request.content))
            return httpx2.Response(201, json={"data": [{"id": "p.1"}]})

        connector = _answering(answer)
        made = await connector.create_playlist("Mix", "of May")
        await connector.create_playlist("Mix", "", public=True)

        assert made.connector_playlist_identifier == "p.1"
        assert bodies == [
            {"attributes": {"name": "Mix", "description": "of May"}},
            {"attributes": {"name": "Mix", "isPublic": True}},
        ]

    async def test_a_refusal_without_a_reason_keeps_the_count(self):
        """A 403, while Apple doesn't say whether the sign-in still works."""
        remote = RemotePlaylists({"p.1": []})

        def answer(request: httpx2.Request) -> httpx2.Response | None:
            if request.url.path.endswith("/storefront"):
                return httpx2.Response(500)
            if request.method == "POST" and remote.writes:
                return httpx2.Response(403)
            return None

        connector = _answering(answer, remote)
        result = await connector.add_songs("p.1", [str(n) for n in range(130)])

        assert (result.added, result.may_be_there) == (100, 0)
        assert result.error == "it answered with an error (403)"

    async def test_a_disconnect_ends_a_write(self):
        remote = RemotePlaylists({"p.1": []})
        storage = FakeTokenStorage(StoredToken(access_token="mut"))

        def answer(request: httpx2.Request) -> None:
            if request.method == "POST":
                storage.token = None

        connector = _answering(answer, remote)
        connector.client._storage = storage

        with pytest.raises(ConnectorAuthRequiredError):
            await connector.add_songs("p.1", [str(n) for n in range(130)])

        assert len(remote.songs["p.1"]) == 100

    async def test_a_song_is_there_gone_or_unanswered(self):
        connector = _apple(RemotePlaylists(gone=frozenset({"2"})))

        assert await connector.has_songs(["1", "2"]) == {"1": True, "2": False}
        down = _answering(lambda _: httpx2.Response(500))
        assert await down.has_songs(["1"]) == {}


class TestNamingAPlaylist:
    @pytest.mark.parametrize(
        "text",
        [
            "p.aB3",
            " p.aB3 ",
            "https://music.apple.com/library/playlist/p.aB3",
            "https://music.apple.com/us/library/playlist/p.aB3?l=en-US",
        ],
    )
    def test_the_id_is_found(self, text: str):
        assert _apple(RemotePlaylists()).parse_playlist_identifier(text) == "p.aB3"

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "Mix",
            "https://music.apple.com/us/playlist/mix/pl.u-aB3",
            "p.1/../p.2",
            "https://example.com/library/playlist/p.aB3",
        ],
    )
    def test_a_shared_link_is_no_id_and_mixd_says_what_to_do(self, text: str):
        with pytest.raises(ValueError, match="pick the playlist from the list"):
            _ = _apple(RemotePlaylists()).parse_playlist_identifier(text)
