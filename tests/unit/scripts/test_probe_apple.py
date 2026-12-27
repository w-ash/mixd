"""What the Apple probe concludes from made-up answers, writes, and never prints.

The expected conclusions about plays come from the table of the story "Which Apple
plays never arrive" in ``docs/backlog/v0.13.x.md``. The answers about hearts have
the shapes of Apple's public reference; nobody has compared them with a real one.
So do the answers about albums.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

import httpx2
import pytest
from typer.testing import CliRunner

from scripts import probe_apple
from scripts.probe_apple import app, probe, relate
from src.infrastructure.connectors._shared.http_client import make_apple_client
from tests.fixtures.connector_transport import FakeTokenStorage

USER_TOKEN = "made-up-user-token"
STARTS = {"search": "paper boats", "library": "tin roof", "playlist": "low tide"}

type Song = dict[str, object]
type Feeds = dict[str, list[Song]]


def catalog_song(number: int, title: str) -> Song:
    return {
        "id": str(number),
        "type": "songs",
        "attributes": {"name": title, "playParams": {"id": str(number)}},
    }


def library_song(number: int, title: str, *, catalog_id: str | None = None) -> Song:
    play_params = {"id": f"i.{number}", "isLibrary": True}
    if catalog_id:
        play_params["catalogId"] = catalog_id
    return {
        "id": f"i.{number}",
        "type": "library-songs",
        "attributes": {"name": title, "playParams": play_params},
    }


SEARCH = catalog_song(901, "Paper Boats")
LIBRARY = catalog_song(902, "Tin Roof (Remastered)")
PLAYLIST = catalog_song(903, "The Low Tide")
OLDER = [catalog_song(number, f"Older {number}") for number in range(100, 140)]


def feed_client(
    feeds: Feeds, requests: list[httpx2.Request] | None = None
) -> httpx2.AsyncClient:
    """A client whose feed answers by ``types``, in pages of ``limit``."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if requests is not None:
            requests.append(request)
        params = request.url.params
        songs = feeds[params["types"]]
        end = int(params["offset"]) + int(params["limit"])
        page: dict[str, object] = {"data": songs[int(params["offset"]) : end]}
        if end < len(songs):
            page["next"] = f"{request.url.path}?offset={end}"
        return httpx2.Response(200, json=page)

    return mock_client(handler)


def mock_client(
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        base_url="https://apple.example", transport=httpx2.MockTransport(handler)
    )


def feeds(songs: list[Song], both: list[Song]) -> Feeds:
    return {"songs": [*songs, *OLDER], "songs,library-songs": [*both, *OLDER]}


class TestAnswers:
    async def test_all_three_listed_as_songs_means_nothing_is_lost(self, capsys):
        window = [PLAYLIST, LIBRARY, SEARCH]

        answered = await probe(feed_client(feeds(window, window)), USER_TOKEN, STARTS)

        assert answered
        assert capsys.readouterr().out == (
            "types=songs, 43 entries\n"
            "  search    yes, as songs, catalogue id: yes\n"
            "  library   yes, as songs, catalogue id: yes\n"
            "  playlist  yes, as songs, catalogue id: yes\n"
            "types=songs,library-songs, 43 entries\n"
            "  search    yes, as songs, catalogue id: yes\n"
            "  library   yes, as songs, catalogue id: yes\n"
            "  playlist  yes, as songs, catalogue id: yes\n"
            "Nothing is lost: types=songs lists all three.\n"
        )

    async def test_listed_only_with_library_songs_means_ask_for_both(self, capsys):
        in_library = library_song(1, "Tin Roof", catalog_id="902")
        uploaded = library_song(2, "Low Tide")

        answered = await probe(
            feed_client(feeds([SEARCH], [uploaded, in_library, SEARCH])),
            USER_TOKEN,
            STARTS,
        )

        out = capsys.readouterr().out
        assert answered
        assert "  library   yes, as library-songs, catalogue id: yes\n" in out
        assert "  playlist  yes, as library-songs, catalogue id: no\n" in out
        assert out.endswith("Listed only with library-songs: library, playlist.\n")

    async def test_listed_with_neither_means_apple_does_not_report_it(self, capsys):
        in_library = library_song(1, "Tin Roof", catalog_id="902")

        answered = await probe(
            feed_client(feeds([SEARCH], [in_library, SEARCH])), USER_TOKEN, STARTS
        )

        assert answered
        assert capsys.readouterr().out.endswith(
            "Listed only with library-songs: library.\nNot listed at all: playlist.\n"
        )

    async def test_an_older_play_of_the_song_does_not_add_its_type(self, capsys):
        window = [library_song(1, "Tin Roof"), SEARCH, *OLDER, LIBRARY]

        await probe(
            feed_client({"songs": window, "songs,library-songs": window}),
            USER_TOKEN,
            STARTS,
        )

        assert (
            "  library   yes, as library-songs, catalogue id: no\n"
            in capsys.readouterr().out
        )

    async def test_a_play_that_both_types_hide_is_named(self, capsys):
        answered = await probe(
            feed_client(feeds([PLAYLIST, LIBRARY, SEARCH], [LIBRARY, SEARCH])),
            USER_TOKEN,
            STARTS,
        )

        assert answered
        assert capsys.readouterr().out.endswith(
            "Listed only without library-songs: playlist.\n"
        )


class TestNoAnswerYet:
    async def test_a_song_behind_an_unnamed_entry_is_unclear(self, capsys):
        """A mistyped title and an older play look like this, so neither is a yes or no."""
        unnamed = catalog_song(904, "Something Else")
        window = [PLAYLIST, unnamed, LIBRARY, SEARCH]

        answered = await probe(feed_client(feeds(window, window)), USER_TOKEN, STARTS)

        out = capsys.readouterr().out
        assert not answered
        assert "  playlist  yes, as songs, catalogue id: yes\n" in out
        assert "  library   unclear, at place 3\n" in out
        assert "  search    unclear, at place 4\n" in out
        assert out.splitlines()[-1].startswith("No answer yet: ")

    async def test_a_song_on_a_later_page_is_not_a_no(self, capsys):
        window = [SEARCH, *OLDER, LIBRARY]

        answered = await probe(
            feed_client({"songs": window, "songs,library-songs": window}),
            USER_TOKEN,
            STARTS,
        )

        assert not answered
        assert "  library   unclear, at place 42\n" in capsys.readouterr().out

    async def test_without_the_song_from_search_a_no_proves_nothing(self, capsys):
        answered = await probe(feed_client(feeds([], [])), USER_TOKEN, STARTS)

        out = capsys.readouterr().out
        assert not answered
        assert out.splitlines()[-1].startswith("No answer yet: ")

    async def test_a_refused_request_is_reported_and_keeps_the_first_answer(
        self, capsys
    ):
        def handler(request: httpx2.Request) -> httpx2.Response:
            if request.url.params["types"] == "songs":
                return httpx2.Response(200, json={"data": [SEARCH]})
            return httpx2.Response(
                400, json={"errors": [{"code": "40005", "status": "400"}]}
            )

        answered = await probe(mock_client(handler), USER_TOKEN, STARTS)

        out = capsys.readouterr().out
        assert not answered
        assert "  search    yes, as songs, catalogue id: yes\n" in out
        assert out.endswith(
            "types=songs,library-songs: Apple refused, HTTP 400, code 40005\n"
        )


class TestRequests:
    async def test_the_two_questions_go_out_with_the_user_token(self):
        requests: list[httpx2.Request] = []
        window = [PLAYLIST, LIBRARY, SEARCH]

        await probe(
            feed_client({"songs": window, "songs,library-songs": window}, requests),
            USER_TOKEN,
            STARTS,
        )

        assert [
            (request.method, request.url.path, request.url.params["types"])
            for request in requests
        ] == [
            ("GET", "/v1/me/recent/played/tracks", "songs"),
            ("GET", "/v1/me/recent/played/tracks", "songs,library-songs"),
        ]
        assert {request.headers["Music-User-Token"] for request in requests} == {
            "made-up-user-token"
        }


class TestPrivacy:
    async def test_no_title_id_or_token_is_printed(self, capsys):
        in_library = library_song(1, "Tin Roof", catalog_id="902")
        window = [library_song(2, "Low Tide"), in_library, SEARCH]

        await probe(feed_client(feeds(window, window)), USER_TOKEN, STARTS)

        printed = "".join(capsys.readouterr()).lower()
        for private in ("paper", "tin roof", "tide", "older", "i.1", "i.2", "90"):
            assert private not in printed
        assert USER_TOKEN not in printed

    async def test_an_answer_that_does_not_parse_names_the_field_only(self, capsys):
        broken = {"id": "i.905", "type": "library-songs", "attributes": "Tin Roof"}

        answered = await probe(
            feed_client({"songs": [broken], "songs,library-songs": [broken]}),
            USER_TOKEN,
            STARTS,
        )

        assert not answered
        assert capsys.readouterr().out == (
            "types=songs: mixd can't read the answer, at data.attributes\n"
        )


class TestCommand:
    @pytest.fixture
    def storage(self, monkeypatch) -> FakeTokenStorage:
        storage = FakeTokenStorage(token={"access_token": USER_TOKEN})
        monkeypatch.setattr(probe_apple, "get_token_storage", lambda: storage)
        return storage

    def run(self, monkeypatch, client: httpx2.AsyncClient, titles: str):
        monkeypatch.setattr(probe_apple, "make_apple_client", lambda _auth: client)
        return CliRunner().invoke(
            app, ["plays", "--user", "made-up-user"], input=titles
        )

    def test_titles_typed_at_the_prompts_are_found_in_the_feed(
        self, monkeypatch, storage
    ):
        window = [PLAYLIST, LIBRARY, SEARCH]

        result = self.run(
            monkeypatch,
            feed_client(feeds(window, window)),
            "paper boats\nTIN ROOF\nThe Low Tide\n",
        )

        assert result.exit_code == 0
        assert result.output.endswith("Nothing is lost: types=songs lists all three.\n")
        assert storage.loads == [("apple", "made-up-user")]

    def test_a_rejected_token_leaves_the_stored_connection_as_it_is(
        self, monkeypatch, storage
    ):
        client = mock_client(
            lambda _request: httpx2.Response(403, json={"errors": [{"code": "40300"}]})
        )

        result = self.run(monkeypatch, client, "Paper Boats\nTin Roof\nLow Tide\n")

        assert result.exit_code == 1
        assert "types=songs: Apple refused, HTTP 403, code 40300\n" in result.output
        assert storage.token == {"access_token": USER_TOKEN}
        assert (storage.saved, storage.extra_updates) == ([], [])

    @pytest.mark.parametrize(
        "titles",
        ["Tide\nTidewater\nLow\n", "Paper Boats\nox\nLow Tide\n"],
        ids=["one-begins-the-other", "too-short"],
    )
    def test_titles_that_could_name_two_songs_are_refused(
        self, monkeypatch, storage, titles
    ):
        result = self.run(monkeypatch, feed_client(feeds([], [])), titles)

        assert result.exit_code == 2
        assert storage.loads == []


FAVORITES = "Loved Things"
SONG_IDS = {"A": "7001", "B": "7002", "C": "7003", "D": "7004", "E": "7005"}
PASTE_LINE = "Copy from here on. It holds no title, name, link, id or token.\n"


def link(letter: str) -> str:
    return f"https://music.apple.com/us/album/made-up/55?i={SONG_IDS[letter]}"


def refusal(status: int, code: str) -> httpx2.Response:
    return httpx2.Response(status, json={"errors": [{"code": code}]})


class FakeApple:
    """Apple Music in memory: A and B have hearts, B is in the library, C is disliked."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.ratings = {SONG_IDS["C"]: -1}
        self.hearts = [SONG_IDS["B"], SONG_IDS["A"]]
        self.library = [SONG_IDS["B"]]
        self.catalogue = list(SONG_IDS.values())
        self.playlist = FAVORITES
        self.favorites_flag = True
        self.refused_extension = ""
        self.rating_type = "rating"
        self.other_ids: dict[str, str] = {}
        self.added = datetime.now(UTC) - timedelta(hours=1)
        self.replies: dict[tuple[str, str], httpx2.Response | Exception] = {}

    @property
    def writes(self) -> list[tuple[str, str]]:
        return [
            (request.method, request.url.path)
            for request in self.requests
            if request.method != "GET"
        ]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        path = request.url.path
        for (method, part), reply in self.replies.items():
            if request.method == method and part in path:
                if isinstance(reply, Exception):
                    raise reply
                return reply
        if request.url.params.get("extend") == self.refused_extension:
            return refusal(400, "40005")
        ids = request.url.params.get("ids", "").split(",")
        match request.method, path.removeprefix("/v1/"):
            case "GET", "me/storefront":
                return self.listing([{"id": "us"}])
            case "GET", "me/library/playlists":
                return self.page(
                    request,
                    [self.playlist_entry(f"Mix {n}", edit=True) for n in range(30)]
                    + [self.playlist_entry(self.playlist, edit=False)],
                    size=25,
                )
            case "GET", "me/library/playlists/p.loved/tracks":
                return self.page(request, [self.track(id_) for id_ in self.hearts], 1)
            case "GET", "catalog/us/songs":
                return self.listing([
                    self.song(id_) for id_ in ids if id_ in self.catalogue
                ])
            case "GET", "me/library/songs":
                return self.listing([
                    {"id": id_, "attributes": self.heart(id_.removeprefix("i."))}
                    for id_ in ids
                ])
            case "GET", "me/ratings/songs":
                return self.listing([
                    {"id": id_, "attributes": {"value": self.ratings[id_]}}
                    for id_ in ids
                    if id_ in self.ratings
                ])
            case "PUT", rating:
                body = json.loads(request.content)
                if body["type"] != self.rating_type:
                    return refusal(400, "40005")
                self.ratings[rating.rsplit("/", 1)[1]] = body["attributes"]["value"]
                return httpx2.Response(200, json={"data": []})
            case "DELETE", rating:
                del self.ratings[rating.rsplit("/", 1)[1]]
                return httpx2.Response(204)
            case "POST", "me/favorites":
                self.hearts.insert(0, request.url.params["ids[songs]"])
                self.library.append(request.url.params["ids[songs]"])
                return httpx2.Response(202)
            case _:
                raise AssertionError(f"unexpected {request.method} {path}")

    @staticmethod
    def listing(data: list[Song]) -> httpx2.Response:
        return httpx2.Response(200, json={"data": data, "meta": {"total": len(data)}})

    @staticmethod
    def page(
        request: httpx2.Request, data: list[Song], size: int, **meta: int
    ) -> httpx2.Response:
        start = int(request.url.params["offset"])
        page: dict[str, object] = {"data": data[start : start + size], "meta": meta}
        if start + size < len(data):
            page["next"] = f"{request.url.path}?offset={start + size}"
        return httpx2.Response(200, json=page)

    @staticmethod
    def playlist_entry(name: str, *, edit: bool) -> Song:
        return {
            "id": "p.mix" if edit else "p.loved",
            "attributes": {
                "name": name,
                "canEdit": edit,
                "hasCatalog": False,
                "isPublic": False,
                "trackTypes": ["library-songs"],
                "playParams": {"id": "p.loved", "kind": "playlist"},
            },
        }

    def heart(self, song_id: str) -> Song:
        return {"inFavorites": song_id in self.hearts} if self.favorites_flag else {}

    def track(self, song_id: str) -> Song:
        return {
            "id": f"i.{song_id}",
            "type": "library-songs",
            "attributes": {
                "name": f"Secret {song_id}",
                "artistName": "Hidden Band",
                "dateAdded": self.added.isoformat(),
                "releaseDate": "2001-01-01",
                "playParams": {
                    "id": f"i.{song_id}",
                    "catalogId": self.other_ids.get(song_id, song_id),
                },
            },
        }

    def song(self, song_id: str) -> Song:
        copies = [{"id": f"i.{song_id}"}] if song_id in self.library else []
        return {
            "id": song_id,
            "attributes": {
                "name": f"Secret {song_id}",
                "artistName": "Hidden Band",
                **self.heart(song_id),
            },
            "relationships": {"library": {"data": copies}},
        }


def put_behind_client(
    monkeypatch, fake: Callable[[httpx2.Request], httpx2.Response]
) -> None:
    """The fake behind the real client, so that its log hooks are there too."""

    def make(_auth: httpx2.Auth) -> httpx2.AsyncClient:
        client = make_apple_client(httpx2.Auth())
        client._transport = httpx2.MockTransport(fake)
        return client

    monkeypatch.setattr(probe_apple, "make_apple_client", make)


@pytest.fixture
def apple(monkeypatch) -> FakeApple:
    fake = FakeApple()
    put_behind_client(monkeypatch, fake)
    return fake


@pytest.fixture
def token_storage(monkeypatch) -> FakeTokenStorage:
    storage = FakeTokenStorage(token={"access_token": USER_TOKEN})
    monkeypatch.setattr(probe_apple, "get_token_storage", lambda: storage)
    return storage


@pytest.fixture
def hearts(apple, token_storage):
    """Run the command with the links of some songs, then with more answers."""

    def run(*options: str, songs: str = "ABCD", then: str = ""):
        links = [link(letter) if letter in songs else "" for letter in "ABC"]
        links += [link(letter) for letter in songs if letter in "DE"]
        typed = "\n".join([FAVORITES, *links, then])
        result = CliRunner().invoke(
            app, ["hearts", "--user", "made-up-user", *options], input=typed
        )
        return result.exit_code, result.output.partition(PASTE_LINE)[2]

    return run


class TestHeartsRead:
    def test_each_place_says_what_it_knows_about_each_song(self, hearts):
        code, out = hearts("--read-only", songs="ABC")

        assert code == 0
        assert out == (
            "Playlists: 31, with that name: 1\n"
            "  canEdit: no\n"
            "  hasCatalog: no\n"
            "  isPublic: no\n"
            "  other playlists with the same three: 0\n"
            "  trackTypes: library-songs\n"
            "  attributes: canEdit, hasCatalog, isPublic, name, playParams, trackTypes\n"
            "  playParams: id, kind\n"
            "\n"
            "Now\n"
            "  playlist entries: 2, meta.total: no\n"
            "  A  playlist: place 2 of 2, library-songs, catalogue id in playParams, "
            "dateAdded less than a day old\n"
            "     inFavorites: yes; in the library: no; "
            "inFavorites there: not given; rating: none\n"
            "  B  playlist: place 1 of 2, library-songs, catalogue id in playParams, "
            "dateAdded less than a day old\n"
            "     inFavorites: yes; in the library: yes; "
            "inFavorites there: yes; rating: none\n"
            "  C  playlist: no\n"
            "     inFavorites: no; in the library: no; "
            "inFavorites there: not given; rating: -1\n"
        )

    def test_an_entry_under_another_id_is_not_a_no(self, apple, hearts):
        apple.other_ids = {SONG_IDS["A"]: "8008"}
        apple.added = datetime(2020, 1, 1, tzinfo=UTC)

        _, out = hearts("--read-only", songs="A")

        assert (
            "  A  playlist: place 2 of 2, library-songs, "
            "found by title, not by catalogue id, dateAdded older than a day\n"
        ) in out

    def test_one_refused_question_leaves_the_others_their_answers(self, apple, hearts):
        apple.replies["GET", "/tracks"] = refusal(500, "50000")

        code, out = hearts("--read-only", songs="A")

        assert code == 0
        assert "  playlist tracks: Apple refused, HTTP 500, code 50000\n" in out
        assert "  A  playlist: no answer\n     inFavorites: yes;" in out

    def test_a_question_is_asked_again_without_a_refused_extension(self, apple, hearts):
        apple.refused_extension = "inFavorites"

        _, out = hearts("--read-only", songs="A")

        assert "  extend=inFavorites: Apple refused, HTTP 400, code 40005\n" in out
        assert "inFavorites: yes; in the library: no" in out

    def test_a_song_that_the_catalogue_lacks_is_named(self, apple, hearts):
        apple.catalogue.remove(SONG_IDS["B"])

        _, out = hearts("--read-only", songs="AB")

        assert "  B  not in the catalogue of your country\n" in out

    def test_a_dead_sign_in_stops_and_is_not_marked(self, apple, hearts, token_storage):
        apple.replies["GET", "/v1/"] = refusal(403, "40300")

        code, out = hearts()

        assert code == 1
        assert out.startswith("  storefront: Apple refused, HTTP 403, code 40300\n")
        assert token_storage.token == {"access_token": USER_TOKEN}
        assert token_storage.rejected == []
        assert (token_storage.saved, token_storage.extra_updates) == ([], [])


class TestHeartsWrite:
    RATING_OF_D = "/v1/me/ratings/songs/7004"

    @pytest.mark.parametrize("answer", ["n\n", "\n", ""], ids=["no", "enter", "end"])
    @pytest.mark.parametrize(
        ("options", "songs"), [((), "ABCD"), (("--favorite",), "ABCE")]
    )
    def test_nothing_is_written_without_a_yes(
        self, apple, hearts, options, songs, answer
    ):
        hearts(*options, songs=songs, then=answer)

        assert len(apple.requests) > 5
        assert apple.writes == []

    def test_read_only_never_offers_to_write(self, apple, hearts):
        hearts("--read-only", songs="ABC", then="y\ny\ny\n")

        assert apple.writes == []

    def test_the_rating_is_set_looked_at_and_removed(self, apple, hearts):
        code, out = hearts(then="y\ny\nn\nn\n")

        assert code == 0
        assert apple.writes == [("PUT", self.RATING_OF_D), ("DELETE", self.RATING_OF_D)]
        assert apple.ratings == {"7003": -1}
        rated = out.partition("With the rating\n")[2]
        during, _, after = rated.partition("After the removal\n")
        assert during.partition("  D  ")[2].splitlines()[1].endswith("rating: 1")
        assert "DELETE: HTTP 204\nThe rating of D is gone.\n" in during
        assert after.partition("  D  ")[2].splitlines()[1].endswith("rating: none")

    @pytest.mark.parametrize(
        ("prepare", "reason"),
        [
            (lambda fake: fake.ratings.update({"7004": -1}), "it has a rating"),
            (lambda fake: fake.hearts.append("7004"), "it has a heart"),
            (
                lambda fake: fake.replies.update({
                    ("GET", "/ratings/"): refusal(500, "50000")
                }),
                "nothing says that it has no rating and no heart",
            ),
            (
                lambda fake: (
                    setattr(fake, "playlist", "Renamed"),
                    setattr(fake, "favorites_flag", False),
                ),
                "nothing says that it has no rating and no heart",
            ),
        ],
        ids=["rated", "hearted", "rating-unknown", "heart-unknown"],
    )
    def test_a_song_that_may_have_a_mark_is_refused(
        self, apple, hearts, prepare, reason
    ):
        prepare(apple)

        code, out = hearts(then="y\ny\ny\ny\n")

        assert code == 1
        assert out.endswith(f"Nothing written to D: {reason}.\n")
        assert apple.writes == []

    def test_leaving_at_a_question_still_removes_the_rating(self, apple, hearts):
        code, out = hearts(then="y\n")

        assert code == 1
        assert apple.ratings == {"7003": -1}
        assert "The rating of D is gone.\n" in out

    @pytest.mark.parametrize(
        "reply", [httpx2.ReadTimeout("slow"), refusal(500, "50000")]
    )
    def test_a_rating_that_may_have_arrived_is_removed(self, apple, hearts, reply):
        apple.replies["PUT", "/ratings/"] = reply

        hearts(then="y\nn\nn\nn\n")

        assert apple.writes[-1] == ("DELETE", self.RATING_OF_D)

    def test_a_missing_list_of_ratings_means_that_no_song_has_one(self, apple, hearts):
        apple.replies["GET", "/ratings/"] = refusal(404, "40400")

        _, out = hearts("--read-only", songs="A")

        assert (
            "  ratings: Apple refused, HTTP 404, code 40400, read as no rating\n" in out
        )
        assert "rating: none\n" in out

    def test_a_refused_rating_shows_its_code_and_sends_no_removal(self, apple, hearts):
        apple.replies["PUT", "/ratings/"] = refusal(403, "40301")

        code, out = hearts(then="y\n")

        assert code == 1
        assert "PUT, type rating: Apple refused, HTTP 403, code 40301\n" in out
        assert apple.writes == [("PUT", self.RATING_OF_D)]

    def test_the_other_name_of_the_type_is_tried_when_apple_refuses_one(
        self, apple, hearts
    ):
        """Apple's reference says "ratings" where its example says "rating"."""
        apple.rating_type = "ratings"

        code, out = hearts(then="y\nn\nn\nn\n")

        assert code == 0
        assert "PUT, type ratings: HTTP 200\n" in out

    def test_a_refused_removal_tells_the_user_what_to_do(self, apple, hearts):
        apple.replies["DELETE", "/ratings/"] = refusal(500, "50000")

        code, out = hearts(then="y\ny\ny\ny\n")

        assert code == 1
        assert "  DELETE: Apple refused, HTTP 500, code 50000\n" in out
        assert (
            "The rating of D may still be there. "
            "Look at D in the app and take its heart back.\n"
        ) in out

    def test_the_favorites_call_shows_whether_the_song_is_in_the_library(
        self, apple, hearts
    ):
        code, out = hearts("--favorite", songs="E", then="y\ny\ny\n")

        assert code == 0
        assert apple.writes == [("POST", "/v1/me/favorites")]
        before, _, after = out.partition("After the favorites call\n")
        assert "E  playlist: no\n     inFavorites: no; in the library: no;" in before
        assert "inFavorites: yes; in the library: yes;" in after
        assert out.endswith("If E has a heart now, take it back in the app.\n")


class TestHeartsPrivacy:
    @pytest.mark.parametrize("status", [None, 403, 500])
    def test_nothing_private_is_printed_or_logged(
        self, apple, hearts, caplog, capfd, status
    ):
        if status:
            for request in ("PUT", "DELETE"):
                apple.replies[request, "/ratings/"] = httpx2.Response(
                    status, json={"errors": [{"code": "1", "detail": "Secret 7004"}]}
                )

        with caplog.at_level("INFO"):
            _, out = hearts(then="y\ny\ny\ny\n")

        warnings = [r.getMessage() for r in caplog.records if r.name != "httpx2"]
        shown = "".join([out, *warnings, *capfd.readouterr()]).lower()
        assert "now\n" in shown
        for private in ("secret", "hidden", "loved", "mix", "700", "i.", "music.apple"):
            assert private not in shown.replace("infavorites", "")
        assert USER_TOKEN not in shown


class TestHeartsLinks:
    def test_a_link_of_either_form_gives_the_song(self, apple, token_storage):
        typed = (
            f"{FAVORITES}\n"
            "https://music.apple.com/us/album/made-up/55?i=7001&uo=4\n"
            "https://music.apple.com/us/song/made-up/7002\n"
            "https://music.apple.com/us/song/7003?l=en\n"
        )

        CliRunner().invoke(
            app, ["hearts", "--read-only", "--user", "made-up-user"], input=typed
        )

        asked = {
            request.url.params["ids"]
            for request in apple.requests
            if request.url.path == "/v1/catalog/us/songs"
        }
        assert asked == {"7001,7002,7003"}

    @pytest.mark.parametrize(
        "wrong",
        [
            "https://music.apple.com/us/album/made-up/55",
            "https://example.com/us/song/made-up/7001",
            "https://[broken",
            "7001",
        ],
    )
    def test_another_link_is_asked_for_again(self, apple, token_storage, wrong):
        result = CliRunner().invoke(
            app,
            ["hearts", "--read-only", "--user", "made-up-user"],
            input=f"{FAVORITES}\n{wrong}\n{link('A')}\n\n\n",
        )

        assert result.exit_code == 0
        assert "Error: That is not an Apple Music link to one song.\n" in result.output

    def test_one_song_under_two_letters_is_refused(self, apple, token_storage):
        result = CliRunner().invoke(
            app,
            ["hearts", "--user", "made-up-user"],
            input=f"{FAVORITES}\n{link('A')}\n\n\n{link('A')}\n",
        )

        assert result.exit_code == 2
        assert apple.requests == []


PROBE_NAME = "mixd test, please delete"
SONG_A, SONG_B, SONG_C, SONG_X = "9002", "8001", "8003", "6003"


class Clock:
    """Time that passes only while the command waits."""

    def __init__(self) -> None:
        self.now = 1000.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class PlaylistApple:
    """Apple Music in memory, with one account in the US and its library.

    Of the chart only A isn't in the library. Of the Japanese chart one song is in
    the US too, one has another id there, and X is in Japan only.
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.posts: list[tuple[str, dict[str, object]]] = []
        self.library = {"9001", SONG_B, SONG_C}
        # Of two entries the catalogue doesn't say that they are in the library.
        self.library_songs = ["8000", SONG_B, "8002", SONG_C]
        self.equivalents = {"6002": "6900"}
        self.playlists: list[Song] = [self.playlist("p.loved", "Favorite Songs")]
        self.entries: list[tuple[float, str]] = []
        self.made_at = 0.0
        self.changed_at = 0.0
        self.delay = 0.0
        self.tells_library = True
        self.adds_to_library = True
        self.keeps_repeats = True
        self.keeps_repeats_of_a_request = True
        self.date_moves_after = 0.0
        self.foreign = "keep"
        self.other_ids: dict[str, str] = {}
        self.failures: dict[int, httpx2.Response | Exception] = {}
        self.arrives_anyway = False
        self.takes_songs_at_once = True
        self.replies: dict[str, httpx2.Response] = {}

    @staticmethod
    def playlist(id_: str, name: str) -> Song:
        return {
            "id": id_,
            "attributes": {"name": name, "canEdit": id_ != "p.loved"},
        }

    @property
    def added(self) -> list[list[str]]:
        """The song ids of each request that added songs."""
        return [
            [song["id"] for song in body["data"]]
            for path, body in self.posts
            if path.endswith("/tracks")
        ]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/v1/")
        if request.method == "POST":
            return self.write(path, json.loads(request.content))
        assert request.method == "GET"
        for part, reply in self.replies.items():
            if part in path:
                return reply
        params = request.url.params
        match path.split("/"):
            case ["me", "storefront"]:
                return FakeApple.listing([{"id": "us"}])
            case ["me", "library", "playlists"]:
                return FakeApple.page(request, self.shown_playlists(), 25)
            case ["me", "library", "playlists", id_]:
                found = [p for p in self.shown_playlists() if p["id"] == id_]
                return FakeApple.listing(found) if found else refusal(404, "40403")
            case ["me", "library", "songs"]:
                return FakeApple.listing([
                    self.entry(id_) for id_ in self.library_songs
                ])
            case ["me", "library", "playlists", "p.probe", "tracks"]:
                shown = [
                    self.entry(id_)
                    for since, id_ in self.entries
                    if self.clock.now >= since + self.delay
                ]
                if not shown:
                    return refusal(404, "40403")
                return FakeApple.page(request, shown, 100, total=len(shown))
            case ["catalog", country, "charts"]:
                ids = {"us": ["9001", SONG_A], "jp": ["6001", "6002", SONG_X]}
                chart = {"data": [self.song(id_) for id_ in ids[country]]}
                return httpx2.Response(200, json={"results": {"songs": [chart]}})
            case ["catalog", "us", "songs"] if "filter[equivalents]" in params:
                other = self.equivalents.get(params["filter[equivalents]"])
                return FakeApple.listing([self.song(other)] if other else [])
            case ["catalog", "us", "songs"]:
                return FakeApple.listing([
                    self.song(id_)
                    for id_ in params["ids"].split(",")
                    if id_ not in {"6002", SONG_X}
                ])
            case _:
                raise AssertionError(f"unexpected {path}")

    def shown_playlists(self) -> list[Song]:
        if self.changed_at and (
            self.clock.now >= self.changed_at + self.date_moves_after
        ):
            changed = str(self.changed_at)
            self.playlists[-1]["attributes"]["lastModifiedDate"] = changed
        return [
            playlist
            for playlist in self.playlists
            if playlist["id"] != "p.probe"
            or self.clock.now >= self.made_at + self.delay
        ]

    def write(self, path: str, body: dict[str, object]) -> httpx2.Response:
        self.posts.append((path, body))
        failure = self.failures.get(len(self.posts))
        if failure is None or self.arrives_anyway:
            answer = self.apply(path, body)
            if failure is None:
                return answer
        if isinstance(failure, Exception):
            raise failure
        return failure

    def apply(self, path: str, body: dict[str, object]) -> httpx2.Response:
        if path == "me/library/playlists":
            made = self.playlist("p.probe", body["attributes"]["name"])
            made["attributes"]["lastModifiedDate"] = "2026-01-01T00:00:00Z"
            self.playlists.append(made)
            self.made_at = self.clock.now
            return httpx2.Response(201, json={"data": [made]})
        assert path == "me/library/playlists/p.probe/tracks"
        if not self.takes_songs_at_once and len(self.shown_playlists()) == 1:
            return refusal(404, "40403")
        ids = [song["id"] for song in body["data"]]
        if SONG_X in ids and self.foreign == "refuse":
            return refusal(400, "40007")
        if not self.keeps_repeats_of_a_request:
            ids = list(dict.fromkeys(ids))
        for id_ in ids:
            if id_ == SONG_X and self.foreign == "drop":
                continue
            if self.keeps_repeats or id_ not in {there for _, there in self.entries}:
                self.entries.append((self.clock.now, id_))
        if self.adds_to_library:
            self.library.update(set(ids) - {SONG_X})
        self.changed_at = self.clock.now
        return httpx2.Response(204)

    def entry(self, song_id: str) -> Song:
        """An entry of a playlist. That of X names no catalogue song."""
        catalog_id = self.other_ids.get(song_id, song_id)
        return library_song(
            int(song_id),
            f"Secret {song_id}",
            catalog_id=None if song_id == SONG_X else catalog_id,
        )

    def song(self, song_id: str) -> Song:
        copies = [{"id": f"i.{song_id}"}] if song_id in self.library else []
        library = {"library": {"data": copies}} if self.tells_library else {}
        return catalog_song(int(song_id), f"Secret {song_id}") | {
            "relationships": library
        }


@pytest.fixture
def clock(monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(probe_apple, "sleep", clock.sleep)
    monkeypatch.setattr(probe_apple, "monotonic", lambda: clock.now)
    return clock


@pytest.fixture
def account(monkeypatch, clock) -> PlaylistApple:
    fake = PlaylistApple(clock)
    put_behind_client(monkeypatch, fake)
    return fake


@pytest.fixture
def state_file(tmp_path) -> Path:
    return tmp_path / "probe-state.json"


@pytest.fixture
def playlists(account, token_storage, state_file):
    """Run the command with the state file, and with these answers typed."""

    def run(*options: str, typed: str = "", state: bool = True) -> tuple[int, str]:
        named = ["--state", str(state_file)] if state else []
        result = CliRunner().invoke(
            app,
            ["playlists", "--user", "made-up-user", *named, *options],
            input=typed,
        )
        return result.exit_code, result.output

    return run


class TestPlaylistWrites:
    def test_the_writes_are_the_four_of_the_plan(self, account, playlists):
        code, out = playlists("--yes")

        assert code == 0
        [(path, body), *_] = account.posts
        assert path == "me/library/playlists"
        assert body["attributes"]["name"] == PROBE_NAME
        assert body["attributes"]["description"]
        assert "relationships" not in body
        assert account.added == [
            [SONG_B, SONG_A, SONG_B],
            [SONG_A, SONG_X, SONG_C],
            [SONG_A] * 100,
        ]
        assert "    songs: B, A, B; entries: 3, pages: 1, meta.total: 3\n" in out
        assert (
            "    songs: B, A, B, A, X (no catalogue id), C, A x100; "
            "entries: 106, pages: 2, meta.total: 106\n"
        ) in out
        assert "    A in the library: yes\n" in out
        assert "    lastModifiedDate: moved\n" in out

    @pytest.mark.parametrize(
        ("agreed", "answer"),
        [(0, "n\n"), (1, "n\n"), (2, "n\n"), (3, "n\n"), (0, "\n"), (0, "")],
    )
    def test_a_no_ends_the_writes_and_keeps_what_was_read(
        self, account, playlists, agreed, answer
    ):
        code, out = playlists(typed="y\n" * agreed + answer)

        assert code == 0
        assert len(account.posts) == agreed
        assert out.count("Only you can take that back, in the app.") == agreed + 1
        assert "No more is written.\n" in out
        assert "A: a song from the chart, not in the library\n" in out
        assert ("    in the list: yes\n" in out) == (agreed > 0)
        assert ("Last, delete the playlist in the app." in out) == (agreed > 0)

    @pytest.mark.parametrize(
        ("write", "failure"),
        [
            *[(write, httpx2.ReadTimeout("slow")) for write in (1, 2, 3, 4)],
            (3, refusal(503, "50300")),
        ],
    )
    def test_a_write_without_an_answer_is_sent_once_and_looked_for(
        self, account, playlists, clock, write, failure
    ):
        account.failures[write] = failure

        code, out = playlists("--yes")

        assert code == 1
        assert len(account.posts) == write
        assert "Apple can have done it. It isn't sent again." in out
        assert "The time is up, and not everything has shown.\n" in out
        assert clock.now >= 1300

    @pytest.mark.parametrize("write", [1, 2, 3, 4])
    def test_a_write_that_arrived_without_an_answer_is_not_repeated(
        self, account, playlists, write
    ):
        account.failures[write] = httpx2.ReadTimeout("slow")
        account.arrives_anyway = True

        code, _ = playlists("--yes")

        assert code == 0
        assert [len(ids) for ids in account.added] == [3, 3, 100]
        assert len(account.playlists) == 2

    def test_songs_go_out_right_after_the_playlist_was_made(
        self, account, playlists, clock
    ):
        account.delay = 100

        _, out = playlists(typed="y\nn\n")

        assert clock.now == 1001
        assert "    by its id: Apple refused, HTTP 404, code 40403\n" in out
        assert "\nW2: Add B, A and B again" in out

    def test_songs_that_were_refused_so_soon_are_added_later(self, account, playlists):
        account.delay = 10
        account.takes_songs_at_once = False

        code, out = playlists("--yes")

        assert code == 0
        first = [SONG_B, SONG_A, SONG_B]
        assert account.added[:2] == [first, first]
        assert len(account.added) == 4
        assert "    songs: B, A, B; entries: 3," in out

    def test_a_refused_playlist_leaves_room_for_another_run(
        self, account, playlists, state_file
    ):
        account.failures[1] = refusal(400, "40005")

        code, out = playlists("--yes")

        assert code == 1
        assert "  Apple refused, HTTP 400, code 40005\nNo playlist was made.\n" in out
        assert len(account.posts) == 1
        assert not state_file.exists()


class TestPlaylistRefusals:
    @pytest.mark.parametrize(
        ("prepare", "reason"),
        [
            (
                lambda fake: fake.library.add(SONG_A),
                "every song of the chart may be in the library already",
            ),
            (
                lambda fake: fake.replies.update({"/charts": refusal(500, "50000")}),
                "Apple doesn't say whether a song is in the library",
            ),
            (
                lambda fake: fake.playlists.append(fake.playlist("p.old", PROBE_NAME)),
                "a playlist with the probe's name exists",
            ),
            (
                lambda fake: fake.replies.update({
                    "library/playlists": refusal(500, "50000")
                }),
                "Apple doesn't say which playlists there are",
            ),
            (
                lambda fake: fake.library.remove(SONG_C),
                "two songs that are surely in the library weren't found",
            ),
            (
                lambda fake: setattr(fake, "tells_library", False),
                "two songs that are surely in the library weren't found",
            ),
        ],
        ids=[
            "in-library",
            "library-unknown",
            "name-taken",
            "names-unknown",
            "one-favorite",
            "no-library-relation",
        ],
    )
    def test_nothing_is_written(self, account, playlists, state_file, prepare, reason):
        prepare(account)

        code, out = playlists("--yes")

        assert code == 1
        assert out.endswith(f"Nothing written: {reason}.\n")
        assert account.posts == []
        assert not state_file.exists()

    def test_a_foreign_song_with_another_id_at_home_is_never_sent(
        self, account, playlists
    ):
        """Apple could put that one into the library: a second new song."""
        account.equivalents[SONG_X] = "6901"
        account.replies |= {
            f"catalog/{country}/charts": httpx2.Response(200, json={"results": {}})
            for country in ("in", "kr", "br", "tr", "id")
        }

        code, out = playlists("--yes")

        assert code == 1
        assert "no song was found that your country surely doesn't have" in out
        assert account.posts == []

    def test_the_state_file_of_an_earlier_run_stops_a_second_one(
        self, account, playlists, state_file
    ):
        """Apple can be late with showing the first playlist."""
        state_file.write_text("{}")

        code, _ = playlists("--yes")

        assert code == 2
        assert account.posts == []

    def test_a_song_that_got_into_the_library_meanwhile_is_not_added(
        self, account, playlists
    ):
        real = account.apply

        def apply(path, body):
            account.library.add(SONG_A)
            return real(path, body)

        account.apply = apply

        code, out = playlists("--yes")

        assert code == 1
        assert "so W2 is left out.\n" in out
        assert account.added == []


class TestFourthWrite:
    def test_after_a_refused_third_write_it_goes_without_the_foreign_song(
        self, account, playlists
    ):
        account.foreign = "refuse"

        code, out = playlists("--yes")

        assert code == 0
        assert account.added[2:] == [[SONG_A, SONG_C]]
        assert "  Apple refused, HTTP 400, code 40007\n" in out
        assert "    songs: B, A, B, A, C; entries: 5," in out

    def test_a_foreign_song_that_is_left_out_changes_nothing(self, account, playlists):
        account.foreign = "drop"

        code, out = playlists("--yes")

        assert code == 0
        assert account.added[2:] == [[SONG_A] * 100]
        assert "  2 of 3 songs are there.\n" in out

    @pytest.mark.parametrize("kind", ["keeps_repeats", "keeps_repeats_of_a_request"])
    def test_without_repeats_there_is_none(self, account, playlists, kind):
        """A hundred times one song needs both kinds of repeat."""
        setattr(account, kind, False)

        code, out = playlists("--yes")

        assert code == 0
        assert len(account.added) == 2
        assert "Repeats don't stay, so there is no W4.\n" in out

    def test_with_an_entry_that_names_no_song_there_is_none(self, account, playlists):
        real = account.entry

        def entry(song_id):
            return library_song(1, "Else") if song_id == SONG_X else real(song_id)

        account.entry = entry

        code, out = playlists("--yes")

        assert code == 1
        assert len(account.added) == 2
        assert "    songs: B, A, B, A, ? (no catalogue id), C; entries: 6," in out
        assert "Some entries name none of the songs, so W4 is left out.\n" in out


class TestPlaylistWatch:
    def test_it_reads_at_growing_distances_and_stops_when_all_is_there(
        self, account, playlists, clock
    ):
        account.delay = 10

        _, out = playlists(typed="y\ny\nn\n")

        assert clock.now == 1017
        assert [line for line in out.splitlines() if line.startswith("  after ")] == [
            "  after 1 s",
            "  after 1 s",
            "  after 16 s",
        ]
        first, _, later = out.partition("  after 16 s\n")
        assert "    by its id: Apple refused, HTTP 404, code 40403\n" in first
        assert later.startswith("    in the list: yes\n    by its id: yes\n")

    def test_a_song_that_stays_out_of_the_library_is_watched_for_five_minutes(
        self, account, playlists, clock
    ):
        account.adds_to_library = False

        _, out = playlists(typed="y\ny\nn\n")

        assert clock.now == 1301
        assert "    A in the library: yes\n" not in out
        assert "  3 of 3 songs are there.\n" in out

    def test_the_date_of_the_change_is_waited_for(self, account, playlists, clock):
        account.date_moves_after = 3

        _, out = playlists(typed="y\ny\nn\n")

        assert clock.now == 1005
        assert "  after 4 s\n    lastModifiedDate: moved\n" in out

    def test_an_entry_under_another_id_says_so(self, account, playlists):
        account.other_ids = {SONG_A: "9900"}

        _, out = playlists(typed="y\ny\nn\n")

        assert "    songs: B, A (another id), B; entries: 3," in out


class TestPlaylistLook:
    def test_it_reads_the_playlist_and_the_library(self, account, playlists):
        account.adds_to_library = False
        playlists(typed="y\ny\nn\n")
        account.library.add(SONG_A)
        written = len(account.posts)

        code, out = playlists("--look")

        assert code == 0
        assert len(account.posts) == written
        assert out.startswith("    in the list: yes\n    by its id: yes\n")
        assert "    songs: B, A, B; entries: 3," in out
        assert out.endswith("    A in the library: yes\n")

    def test_a_deleted_playlist_shows_its_answer(self, account, playlists):
        playlists(typed="y\nn\n")
        account.playlists.pop()

        code, out = playlists("--look")

        assert code == 0
        assert (
            "    in the list: no\n    by its id: Apple refused, HTTP 404, code 40403\n"
        ) in out

    def test_a_playlist_that_came_late_is_found_by_its_name(
        self, account, playlists, state_file
    ):
        account.failures[1] = httpx2.ReadTimeout("slow")
        playlists("--yes")
        account.playlists.append(account.playlist("p.probe", PROBE_NAME))

        _, out = playlists("--look")

        assert "    in the list: yes\n    by its id: yes\n" in out
        assert json.loads(state_file.read_text())["playlist_id"] == "p.probe"

    def test_without_the_state_file_it_says_what_it_needs(self, account, playlists):
        playlists(typed="y\nn\n")

        code, out = playlists("--look", state=False)

        assert code == 0
        assert "    by its id: yes\n" in out
        assert "    A in the library" not in out
        assert "that needs --state with the file of the first run.\n" in out


class TestPlaylistPrivacy:
    @pytest.mark.parametrize("status", [None, 400, 500])
    def test_nothing_private_is_printed_or_logged(
        self, account, playlists, state_file, caplog, capfd, status
    ):
        if status:
            account.failures[3] = httpx2.Response(
                status, json={"errors": [{"code": "1", "detail": "Secret 9002"}]}
            )

        with caplog.at_level("INFO"):
            _, out = playlists("--yes")
            _, looked = playlists("--look")

        warnings = [r.getMessage() for r in caplog.records if r.name != "httpx2"]
        shown = "".join([out, looked, *warnings, *capfd.readouterr()]).lower()
        assert "songs: b, a, b" in shown
        for private in (
            "secret", "hidden", "favorite songs", "mixd test", "p.probe", "p.loved",
            "i.", "http:", "https:", "music.apple", "900", "800", "600",
            USER_TOKEN, str(state_file).lower(),
        ):  # fmt: skip
            assert private not in shown

    def test_the_state_file_holds_the_address_for_its_owner_only(
        self, playlists, state_file
    ):
        playlists("--yes")

        assert json.loads(state_file.read_text())["address_to_try"] == (
            "https://music.apple.com/library/playlist/p.probe"
        )
        assert state_file.stat().st_mode & 0o777 == 0o600


def album(
    number: int, name: str, artist: str, *, songs: int = 10, **attributes: object
) -> Song:
    """An album as Apple's reference shows it. ``by`` names its linked artists."""
    linked = attributes.pop("by", [artist])
    return {
        "id": str(number),
        "type": "albums",
        "attributes": {
            "name": name,
            "artistName": artist,
            "trackCount": songs,
            "isSingle": False,
            "isCompilation": False,
            "upc": f"00{number:012}",
            **attributes,
        },
        "relationships": {
            "artists": {
                "data": [
                    {"id": str(place), "type": "artists", "attributes": {"name": by}}
                    for place, by in enumerate(linked)
                ]
            },
            "tracks": {
                "data": [{"id": f"{number}{n}", "type": "songs"} for n in range(songs)]
            },
        },
    }


class AlbumApple:
    """Apple's public catalogue in memory. A request for albums takes two seconds."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.requests: list[httpx2.Request] = []
        self.albums = [
            album(
                502,
                "Lux Prima",
                "Karen O & Danger Mouse",
                by=["Karen O", "Danger Mouse"],
            ),
            album(503, "Jar of Flies - EP", "Alice in Chains", songs=7),
            album(504, "Crimson II", "Edge of Sanity", songs=1),
            album(505, "Crimson", "Edge of Sanity", songs=1, isSingle=True),
            album(506, "Drive By (Live)", "The Necks", songs=3),
            album(507, "Now and Then - Single", "The Beatles", songs=1),
            album(508, "Now and Then - Single", "The Beatles", songs=2),
        ]
        self.others = [album(n, f"Other {n}", "Nobody") for n in range(600, 730)]
        self.cache: str | None = "TCP_MISS from a made-up host"
        self.wants_sign_in = False
        self.replies: dict[str, httpx2.Response] = {}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.wants_sign_in and "Music-User-Token" not in request.headers:
            return refusal(403, "40300")
        params = request.url.params
        headers = {"x-cache": self.cache} if self.cache else {}
        everything = [*self.albums, *self.others]
        match request.method, request.url.path:
            case "GET", "/v1/catalog/us/search":
                hits = [
                    hit
                    for hit in self.albums
                    if hit["attributes"]["name"].split()[0] in params["term"]
                ]
                if "Rumours" in params["term"]:
                    hits = self.others
                results = {"albums": {"data": hits}} if hits else {}
                return httpx2.Response(200, json={"results": results})
            case "GET", "/v1/catalog/us/albums":
                self.clock.sleep(2)
                if params["ids"] in self.replies:
                    return self.replies[params["ids"]]
                assert params["include"] == "artists"
                ids = params["ids"].split(",")
                found = [one for one in everything if one["id"] in ids]
                return httpx2.Response(200, json={"data": found}, headers=headers)
            case _:
                raise AssertionError(f"unexpected {request.method} {request.url.path}")

    @property
    def batches(self) -> list[list[str]]:
        """The ids of each request for albums."""
        return [
            request.url.params["ids"].split(",")
            for request in self.requests
            if request.url.path.endswith("/albums")
        ]


@pytest.fixture
def catalogue(monkeypatch, clock) -> AlbumApple:
    fake = AlbumApple(clock)
    put_behind_client(monkeypatch, fake)
    return fake


@pytest.fixture
def albums(catalogue, token_storage):
    def run(*options: str) -> tuple[int, str]:
        result = CliRunner().invoke(app, ["albums", *options])
        return result.exit_code, result.output

    return run


class TestAlbumFacts:
    def test_the_named_record_is_described_and_not_its_neighbour(self, albums):
        code, out = albums()

        assert code == 0
        assert (
            'one long song, 1 expected: "Crimson", credit "Edge of Sanity"\n'
            "    isSingle: yes\n"
            "    isCompilation: no\n"
            "    ending of the title: none\n"
            "    songs: 1, others: 0, trackCount: 1\n"
            "    barcode: 14 characters, 00000000000505\n"
            "    artists: 1: Edge of Sanity (same)\n"
        ) in out
        assert "Crimson II" not in out

    def test_of_two_with_one_title_the_one_with_the_right_songs_is_taken(self, albums):
        _, out = albums()

        assert "    songs: 2, others: 0, trackCount: 2\n" in out
        assert out.count("trackCount: 1\n") == 1

    def test_an_ep_shows_its_ending_and_a_joint_credit_its_parts(self, albums):
        _, out = albums()

        assert '\nEP: "Jar of Flies - EP"' in out
        assert "    ending of the title: EP\n" in out
        assert '\nA & B: "Lux Prima", credit "Karen O & Danger Mouse"\n' in out
        assert (
            "    artists: 2: Karen O (part of it); Danger Mouse (part of it)\n" in out
        )

    def test_a_record_that_apple_does_not_have_is_named(self, albums):
        _, out = albums()

        assert (
            "  Radiohead OK Computer: not among the 0 albums that Apple found\n" in out
        )

    def test_what_apple_leaves_out_is_not_read_as_a_no(self, catalogue, albums):
        bare = album(503, "Jar of Flies", "Alice in Chains", songs=0, by=[])
        bare["attributes"] = {
            "name": "Jar of Flies",
            "artistName": "Alice in Chains",
        }
        catalogue.albums = [bare]

        _, out = albums()

        assert (
            "    isSingle: not given\n"
            "    isCompilation: not given\n"
            "    ending of the title: none\n"
            "    songs: 0, others: 0, trackCount: not given\n"
            "    barcode: not given\n"
            "    artists: none\n"
        ) in out

    @pytest.mark.parametrize(
        ("artist", "credit", "relation"),
        [
            ("Danger  mouse", "Danger Mouse", "same"),
            ("Karen O", "Karen O & Danger Mouse", "part of it"),
            ("Air", "Airbourne", "none"),
            ("Port", "Fairport", "none"),
            ("Beyonce", "Beyonc\u00e9", "none"),
            ("", "Danger Mouse", "no name given"),
        ],
    )
    def test_a_name_relates_to_the_credit_as_whole_words(
        self, artist, credit, relation
    ):
        assert relate(artist, credit) == relation


class TestAlbumIds:
    def test_an_id_that_apple_does_not_have_does_not_stop_the_rest(
        self, catalogue, albums
    ):
        catalogue.replies["888"] = refusal(404, "40400")

        code, out = albums("--album", "777", "--album", "888", "--album", "506")

        assert code == 0
        assert "  777: Apple doesn't have it\n" in out
        assert "  888: Apple refused, HTTP 404, code 40400\n" in out
        assert "  888: Apple doesn't have it" not in out
        assert '\ngiven: "Drive By (Live)", credit "The Necks"\n' in out

    def test_an_unknown_id_is_asked_for_beside_a_known_one(self, catalogue, albums):
        _, out = albums()

        assert ["503", "1"] in catalogue.batches
        assert "  the known one is there: yes\n" in out


class TestAlbumCosts:
    def test_time_and_size_are_told_for_25_and_100_other_albums(
        self, catalogue, albums
    ):
        catalogue.others[-1]["relationships"]["tracks"]["next"] = "/v1/more"

        _, out = albums()

        *_, few, many = catalogue.batches
        assert (len(few), len(many)) == (25, 100)
        assert not set(few) & set(many)
        assert "  100 albums: 100 albums with 1000 songs and videos, 2.0 s, " in out
        assert "albums with more songs on a next page: 1, from Apple's cache: no" in out

    def test_too_few_albums_are_not_passed_off_as_100(self, catalogue, albums):
        catalogue.others = catalogue.others[:40]

        _, out = albums()

        assert "  25 albums: 25 albums with " in out
        assert "  100 albums: the searches gave only 47\n" in out


class TestAlbumSignIn:
    def test_it_only_reads_and_uses_no_stored_sign_in(
        self, catalogue, albums, token_storage
    ):
        _, out = albums()

        assert token_storage.loads == []
        assert {request.method for request in catalogue.requests} == {"GET"}
        assert not any("Music-User-Token" in r.headers for r in catalogue.requests)
        assert out.endswith("\nThe catalogue answers without a sign-in.\n")

    @pytest.mark.parametrize("cache", ["TCP_MEM_HIT from a made-up host", None])
    def test_answers_that_can_come_from_the_cache_prove_nothing(
        self, catalogue, albums, cache
    ):
        catalogue.cache = cache

        _, out = albums()

        assert out.endswith("so this proves nothing.\n")

    def test_a_catalogue_that_wants_a_sign_in_is_read_with_user(
        self, catalogue, albums, token_storage
    ):
        catalogue.wants_sign_in = True

        refused, without = albums()
        code, out = albums("--user", "made-up-user")

        assert refused == 1
        assert without.endswith("without a sign-in. Try it with --user.\n")
        assert code == 0
        assert '\nEP: "Jar of Flies - EP"' in out
        assert token_storage.loads == [("apple", "made-up-user")]
        assert USER_TOKEN not in out
        assert "made-up-user" not in out
        assert "without a sign-in" not in out
