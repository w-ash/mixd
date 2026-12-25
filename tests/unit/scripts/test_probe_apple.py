"""What the Apple probe concludes from made-up answers, writes, and never prints.

The expected conclusions about plays come from the table of the story "Which Apple
plays never arrive" in ``docs/backlog/v0.13.x.md``. The answers about hearts have
the shapes of Apple's public reference; nobody has compared them with a real one.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import json

import httpx2
import pytest
from typer.testing import CliRunner

from scripts import probe_apple
from scripts.probe_apple import app, probe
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
    def page(request: httpx2.Request, data: list[Song], size: int) -> httpx2.Response:
        start = int(request.url.params["offset"])
        page: dict[str, object] = {"data": data[start : start + size]}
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


@pytest.fixture
def apple(monkeypatch) -> FakeApple:
    """The fake behind the real client, so that its log hooks are there too."""
    fake = FakeApple()

    def make(_auth: httpx2.Auth) -> httpx2.AsyncClient:
        client = make_apple_client(httpx2.Auth())
        client._transport = httpx2.MockTransport(fake)
        return client

    monkeypatch.setattr(probe_apple, "make_apple_client", make)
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
