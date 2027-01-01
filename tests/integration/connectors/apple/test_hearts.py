"""Hearts on Apple Music at the transport boundary: which playlist mixd reads, what
it makes of an entry, and what it sends for a like.

The contract suite covers what is the same on every service.
"""

import json

import httpx2
import pytest

from src.domain.entities import Track
from src.domain.entities.likes import LikeToRemove
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ConnectorAuthRequiredError,
    ServiceUnavailableError,
)
from src.infrastructure.connectors.apple.hearts import (
    check_hearts,
    read_hearts,
    remove_hearts,
    send_hearts,
)
from tests.fixtures import make_track
from tests.fixtures.connector_transport import FakeTokenStorage, Handler, recording
from tests.integration.connectors.apple.conftest import (
    MUSIC_USER_TOKEN,
    TEST_USER_ID,
    invalid_mut_error_body,
    song_payload,
)

TRACKS = "/v1/me/library/playlists/p.favorites/tracks"
RATINGS = "/v1/me/ratings/songs"
CATALOG = "/v1/catalog/us/songs"
REFUSED = httpx2.Response(403, json=invalid_mut_error_body())


def _playlist(
    name: str, *, can_edit: bool = False, has_catalog: bool = False
) -> dict[str, object]:
    return {
        "id": "p.favorites" if name.startswith("Favo") else f"p.{name}",
        "type": "library-playlists",
        "attributes": {
            "name": name,
            "canEdit": can_edit,
            "hasCatalog": has_catalog,
            "isPublic": False,
        },
    }


FAVORITES = _playlist("Favorite Songs")


def _entry(song_id: str = "1", **overrides: object) -> dict[str, object]:
    play_params = {"id": f"i.{song_id}", "isLibrary": True, "catalogId": song_id}
    attributes = {"name": "Vampire", "artistName": "Olivia Rodrigo"}
    return {
        "id": f"i.{song_id}",
        "type": "library-songs",
        "attributes": attributes | {"playParams": play_params},
    } | overrides


def _tracks(*entries: object, total: int | None = None) -> httpx2.Response:
    meta = {"total": len(entries) if total is None else total}
    return httpx2.Response(200, json={"data": entries, "meta": meta})


def _data(*items: object) -> httpx2.Response:
    return httpx2.Response(200, json={"data": items})


def _apple(
    *playlists: object, languages: tuple[str, ...] = ("en-US",), **answers: object
) -> Handler:
    """An account with these playlists. ``answers`` go by the path's last word."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        given = answers.get("tracks" if path == TRACKS else "")
        if isinstance(given, httpx2.Response):
            return given
        match path:
            case "/v1/me/storefront":
                tags = {"supportedLanguageTags": languages}
                return _data({"id": "us", "type": "storefronts", "attributes": tags})
            case "/v1/me/library/playlists":
                return _data(*playlists)
            case _ if path == TRACKS:
                return _tracks(_entry())
            case _ if path == CATALOG:
                catalog = answers.get("catalog")
                if isinstance(catalog, httpx2.Response):
                    return catalog
                ids = request.url.params["ids"].split(",")
                return _data(*(song_payload(i) for i in ids))
            case _:
                return httpx2.Response(500)

    return answer


@pytest.fixture
def connect(make_client):
    """An Apple client that knows its storefront, over a handler."""

    def _connect(handler: Handler):
        client = make_client(handler)
        client.cached_storefront = "us"
        return client

    return _connect


class TestThePlaylist:
    @pytest.mark.parametrize("name", ["Favorite Songs", "Favourite Songs"])
    async def test_it_goes_by_its_english_name(self, connect, name: str):
        others = [_playlist("Workout"), _playlist("Mix", has_catalog=True)]

        page = await read_hearts(connect(_apple(*others, _playlist(name))), None)

        assert [like.song.connector_track_identifier for like in page.songs] == ["1"]

    @pytest.mark.parametrize(
        ("supported", "asked"),
        [
            (("de-DE", "en-GB"), "en-GB"),
            (("en-us", "es-MX"), "en-us"),
            (("ja",), None),
        ],
    )
    async def test_the_names_are_asked_for_in_english_where_apple_has_it(
        self, connect, supported: tuple[str, ...], asked: str | None
    ):
        handler, requests = recording(_apple(FAVORITES, languages=supported))

        await read_hearts(connect(handler), None)

        [listing] = [r for r in requests if r.url.path.endswith("/playlists")]
        assert listing.url.params.get("l") == asked

    @pytest.mark.parametrize(
        "playlists",
        [
            [],
            # The user's own, whatever its name, and one that somebody published.
            [_playlist("Favorite Songs", can_edit=True)],
            [_playlist("Mix", has_catalog=True)],
        ],
        ids=["none", "editable", "published"],
    )
    async def test_without_one_the_user_has_no_hearts(self, connect, playlists):
        page = await read_hearts(connect(_apple(*playlists)), None)

        assert (page.songs, page.cursor, page.total) == ((), None, 0)

    @pytest.mark.parametrize(
        "playlists",
        [
            [FAVORITES, FAVORITES],
            [_playlist("Lieblingstitel")],
            [_playlist("Favorite Songs", has_catalog=True)],
        ],
        ids=["two", "another name", "published namesake"],
    )
    async def test_mixd_says_so_when_it_cant_tell(self, connect, playlists):
        with pytest.raises(ConnectorActionRequiredError, match="can't tell which"):
            await read_hearts(connect(_apple(*playlists)), None)

    async def test_every_page_of_playlists_is_read(self, connect):
        base = _apple(FAVORITES)

        def answer(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/playlists") and not request.url.params.get(
                "offset"
            ):
                more = f"{request.url.path}?offset=1"
                first = [_playlist("Aja", can_edit=True)]
                return httpx2.Response(200, json={"data": first, "next": more})
            return base(request)

        page = await read_hearts(connect(answer), None)

        assert len(page.songs) == 1

    async def test_one_that_cant_be_read_doesnt_hide_the_favorites(self, connect):
        broken = {"id": "p.broken", "type": "library-playlists"}

        page = await read_hearts(connect(_apple(broken, FAVORITES)), None)

        assert len(page.songs) == 1

    @pytest.mark.parametrize("refused", ["/v1/me/library/playlists", TRACKS])
    async def test_a_refusal_there_is_no_dead_sign_in_while_apple_takes_it_elsewhere(
        self, connect, storage: FakeTokenStorage, refused: str
    ):
        base = _apple(FAVORITES)

        def answer(request: httpx2.Request) -> httpx2.Response:
            return REFUSED if request.url.path == refused else base(request)

        with pytest.raises(ServiceUnavailableError):
            await read_hearts(connect(answer), None)

        assert storage.rejected == []


class TestAnEntry:
    async def test_the_song_is_the_one_of_the_catalog(self, connect):
        [like] = (await read_hearts(connect(_apple(FAVORITES)), None)).songs

        assert like.song.isrc == "USUM72309818"
        assert like.liked_at is None

    async def test_a_song_that_left_the_catalog_stands_for_itself(self, connect):
        handler = _apple(FAVORITES, catalog=_data())

        [like] = (await read_hearts(connect(handler), None)).songs

        song = like.song
        assert (song.connector_track_identifier, song.title) == ("1", "Vampire")

    async def test_one_without_a_song_is_counted_and_one_unreadable_too(self, connect):
        uploaded = _entry("2", attributes={"name": "Mine", "playParams": {"id": "i.2"}})
        video = _entry("3", type="library-music-videos")
        broken = _entry("4", attributes={})
        handler = _apple(FAVORITES, tracks=_tracks(_entry(), uploaded, video, broken))

        page = await read_hearts(connect(handler), None)

        assert [like.song.connector_track_identifier for like in page.songs] == ["1"]
        assert (page.empty, page.unreadable, page.total) == (2, 1, 4)

    async def test_a_playlist_without_songs_can_answer_404(self, connect):
        """Inference: a playlist that Apple just listed is there, so it is empty."""
        handler = _apple(FAVORITES, tracks=httpx2.Response(404, json={"errors": []}))

        page = await read_hearts(connect(handler), None)

        assert (page.songs, page.total) == ((), 0)

    async def test_an_empty_later_page_is_not_the_end(self, connect):
        """Apple gives a next page only when there is more."""
        handler = _apple(FAVORITES, tracks=httpx2.Response(200, json={"data": []}))

        with pytest.raises(ServiceUnavailableError):
            await read_hearts(connect(handler), f"{TRACKS}?offset=100")

    @pytest.mark.parametrize(
        "answers",
        [
            {"tracks": _tracks(total=3)},
            {"catalog": httpx2.Response(500)},
        ],
        ids=["empty before the total", "no catalog"],
    )
    async def test_a_page_that_lacks_songs_is_an_error(self, connect, answers):
        with pytest.raises(ServiceUnavailableError):
            await read_hearts(connect(_apple(FAVORITES, **answers)), None)


def _song(apple_id: str) -> Track:
    return make_track(connector_track_identifiers={"apple": apple_id})


def _rated(**ratings: int) -> httpx2.Response:
    return _data(
        *(
            {"id": song.removeprefix("song"), "attributes": {"value": value}}
            for song, value in ratings.items()
        )
    )


class TestSending:
    @staticmethod
    def _handler(ratings: httpx2.Response, put: httpx2.Response | None = None):
        def answer(request: httpx2.Request) -> httpx2.Response:
            if request.method == "PUT":
                return put or httpx2.Response(200, json={"data": []})
            if request.url.path == RATINGS:
                return ratings
            return _apple()(request)

        return recording(answer)

    async def test_only_a_song_without_a_rating_is_rated(self, connect):
        """A second heart is needless, and a dislike is the user's own word."""
        handler, requests = self._handler(_rated(song1=1, song2=-1))

        results = await send_hearts(
            connect(handler), [_song("1"), _song("2"), _song("3")]
        )

        assert [r.outcome for r in results] == ["liked", "unsendable", "liked"]
        [write] = [r for r in requests if r.method == "PUT"]
        assert write.url.path == f"{RATINGS}/3"
        assert write.headers["Music-User-Token"] == MUSIC_USER_TOKEN
        assert json.loads(write.content) == {
            "type": "rating",
            "attributes": {"value": 1},
        }

    async def test_a_404_for_several_songs_says_nothing_of_each(self, connect):
        """One id that Apple doesn't know must not hide the dislike of another song."""

        def answer(request: httpx2.Request) -> httpx2.Response:
            if request.method == "PUT":
                return httpx2.Response(200, json={"data": []})
            if request.url.params["ids"] == "2":
                return _rated(song2=-1)
            return httpx2.Response(404, json={"errors": []})

        handler, requests = recording(answer)

        results = await send_hearts(connect(handler), [_song("1"), _song("2")])

        assert [r.outcome for r in results] == ["liked", "unsendable"]
        assert [r.url.path for r in requests if r.method == "PUT"] == [f"{RATINGS}/1"]

    async def test_nothing_is_written_while_the_rating_is_not_known(self, connect):
        """It could be a dislike. One request failed, however many songs it was for."""
        handler, requests = self._handler(httpx2.Response(500))

        results = await send_hearts(connect(handler), [_song("1"), _song("2")])

        assert [(r.outcome, r.shares_request) for r in results] == [
            ("failed", True)
        ] * 2
        assert [r for r in requests if r.method == "PUT"] == []

    @pytest.mark.parametrize(
        "refusal", [REFUSED, httpx2.Response(404, json={"errors": []})]
    )
    async def test_a_song_that_apple_refuses_for_good_costs_only_itself(
        self, connect, storage: FakeTokenStorage, refusal: httpx2.Response
    ):
        """The storefront still answers, so the sign-in is not what it refused."""
        handler, _ = self._handler(_rated(), put=refusal)

        [result] = await send_hearts(connect(handler), [_song("1")])

        assert result.outcome == "unsendable"
        assert storage.rejected == []

    @pytest.mark.parametrize(
        ("status", "may_be_there"), [(400, False), (429, False), (503, True)]
    )
    async def test_only_a_like_without_an_answer_may_be_there(
        self, connect, status: int, may_be_there: bool
    ):
        handler, _ = self._handler(_rated(), put=httpx2.Response(status))

        [result] = await send_hearts(connect(handler), [_song("1")])

        assert (result.outcome, result.may_be_there) == ("failed", may_be_there)

    async def test_a_like_whose_answer_got_lost_may_be_there(self, connect):
        def answer(request: httpx2.Request) -> httpx2.Response:
            if request.method == "PUT":
                raise httpx2.ReadTimeout("slow", request=request)
            return _rated()

        [result] = await send_hearts(connect(answer), [_song("1")])

        assert (result.outcome, result.may_be_there) == ("failed", True)

    async def test_a_refusal_that_cant_be_explained_is_sent_once(
        self, connect, storage: FakeTokenStorage
    ):
        """The storefront is down, so nobody knows whether the sign-in is dead."""

        def answer(request: httpx2.Request) -> httpx2.Response:
            if request.method == "PUT":
                return REFUSED
            if request.url.path == RATINGS:
                return _rated()
            return httpx2.Response(503)

        handler, requests = recording(answer)

        [result] = await send_hearts(connect(handler), [_song("1")])

        assert (result.outcome, result.may_be_there) == ("failed", False)
        assert len([r for r in requests if r.method == "PUT"]) == 1
        assert storage.rejected == []

    async def test_a_disconnect_ends_a_run_at_its_next_batch(
        self, connect, storage: FakeTokenStorage
    ):
        handler, requests = self._handler(_rated())
        client = connect(handler)
        await send_hearts(client, [_song("1")])
        storage.token = None

        with pytest.raises(ConnectorAuthRequiredError):
            await send_hearts(client, [_song("2")])

        assert [r.url.path for r in requests if r.method == "PUT"] == [f"{RATINGS}/1"]

    async def test_a_dead_sign_in_ends_it(self, connect, storage: FakeTokenStorage):
        with pytest.raises(ConnectorAuthRequiredError):
            await send_hearts(connect(lambda _: REFUSED), [_song("1")])

        assert storage.rejected == [("apple", TEST_USER_ID, MUSIC_USER_TOKEN)]


class TestChecking:
    async def test_a_song_that_apple_says_nothing_of_is_left_out(self, connect):
        yes, no, silent = _song("1"), _song("2"), _song("3")

        def answer(request: httpx2.Request) -> httpx2.Response:
            assert request.url.params["extend"] == "inFavorites"
            assert request.headers["Music-User-Token"] == MUSIC_USER_TOKEN
            return _data(
                song_payload("1", inFavorites=True),
                song_payload("2", inFavorites=False),
                song_payload("3"),
            )

        assert await check_hearts(connect(answer), [yes, no, silent]) == {
            yes.id: True,
            no.id: False,
        }

    async def test_a_request_asks_about_300_songs_at_most(self, connect):
        """Apple documents that limit."""
        handler, requests = recording(lambda _: _data())

        await check_hearts(connect(handler), [_song(str(n)) for n in range(301)])

        asked = [len(r.url.params["ids"].split(",")) for r in requests]
        assert asked == [300, 1]

    async def test_a_refusal_there_is_no_dead_sign_in_either(
        self, connect, storage: FakeTokenStorage
    ):
        def answer(request: httpx2.Request) -> httpx2.Response:
            return REFUSED if request.url.path == CATALOG else _apple()(request)

        assert await check_hearts(connect(answer), [_song("1")]) == {}
        assert storage.rejected == []

    async def test_a_dead_sign_in_is_no_empty_answer(
        self, connect, storage: FakeTokenStorage
    ):
        with pytest.raises(ConnectorAuthRequiredError):
            await check_hearts(connect(lambda _: REFUSED), [_song("1")])

        assert storage.rejected == [("apple", TEST_USER_ID, MUSIC_USER_TOKEN)]


async def test_a_song_keeps_its_rating_while_apple_says_nothing_about_it(connect):
    """It could be a dislike, and the request deletes a rating whatever it says."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(204 if request.method == "DELETE" else 500)

    handler, requests = recording(answer)

    [result] = await remove_hearts(connect(handler), [LikeToRemove(_song("1"), ("1",))])

    assert result.outcome == "failed"
    assert [r for r in requests if r.method == "DELETE"] == []
