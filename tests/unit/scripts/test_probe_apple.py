"""What the Apple play probe concludes from made-up feeds, and what it never prints.

The expected conclusions come from the table of the story "Which Apple plays
never arrive" in ``docs/backlog/v0.13.x.md``.
"""

from collections.abc import Callable

import httpx2
import pytest
from typer.testing import CliRunner

from scripts import probe_apple
from scripts.probe_apple import app, probe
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
        monkeypatch.setattr(
            probe_apple, "make_apple_music_client", lambda _auth: client
        )
        return CliRunner().invoke(app, ["--user", "made-up-user"], input=titles)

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
        assert storage.loads == [("apple_music", "made-up-user")]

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
