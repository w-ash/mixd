"""What the user plays, over HTTP: read it, steer it, mark the song.

Spotify is the only double: its requests, also those to its token endpoint, end in a
transport that the test answers.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
import time
from urllib.parse import parse_qsl

import httpx2
import pytest
from sqlalchemy import event, func, select

from src.application.use_cases import playing_track
from src.infrastructure.connectors._shared import http_client, oauth
from src.infrastructure.connectors._shared.rate_limiting import ConnectorRateLimiter
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from src.infrastructure.connectors.spotify import auth, client as spotify_client, player
from src.infrastructure.persistence.database.db_connection import (
    get_engine,
    get_session,
)
from src.infrastructure.persistence.database.models import metadata
from src.infrastructure.persistence.database.user_context import user_context
from src.infrastructure.persistence.repositories import token_storage
from tests.fixtures.tenants import TEST_USER_ID
from tests.integration.api.conftest import client_for

pytestmark = pytest.mark.usefixtures("client")

SCOPES = (
    "playlist-modify-private playlist-modify-public playlist-read-collaborative "
    "playlist-read-private user-library-read user-read-recently-played"
)
PLAYER_SCOPES = "user-modify-playback-state user-read-currently-playing"

SONG_ID = "airbag".ljust(22, "0")
SONG = {
    "id": SONG_ID,
    "name": "Airbag",
    "type": "track",
    "artists": [{"id": "artist-1", "name": "Radiohead"}],
    "album": {"id": "album-1", "name": "OK Computer"},
    "duration_ms": 284_000,
    "external_ids": {"isrc": "GBAYE9700100"},
    "external_urls": {"spotify": f"https://open.spotify.com/track/{SONG_ID}"},
}
PLAYING = {
    "is_playing": True,
    "progress_ms": 12_000,
    "currently_playing_type": "track",
    "item": SONG,
    "actions": {"disallows": {"resuming": True, "skipping_prev": True}},
}
SILENCE = httpx2.ReadTimeout("no answer")
NO_WAY_THERE = httpx2.ConnectTimeout("no connection")
NOT_SENT = "mixd can't reach Spotify right now, so nothing was sent."
QUOTA = httpx2.Response(
    429,
    json={"error": {"status": 429, "reason": "QUOTA_EXCEEDED"}},
    headers={"Retry-After": "600"},
)

type Answer = httpx2.Response | Exception | Awaitable[httpx2.Response]


class Spotify:
    """Answers each path as the test says, and remembers what it was asked."""

    def __init__(self) -> None:
        self.answers: dict[str, Answer | Callable[[], Answer]] = {
            "/me/player/currently-playing": httpx2.Response(200, json=PLAYING),
            "/tracks": httpx2.Response(200, json={"tracks": [SONG]}),
        }
        self.asked: list[tuple[str, str]] = []
        self.parameters: list[dict[str, str]] = []
        self.time_limits: list[dict[str, float]] = []
        self.signed_in_as: list[str] = []
        self.refreshed_with: list[str] = []
        self.refused: set[str] = set()

    def __call__(
        self, request: httpx2.Request
    ) -> httpx2.Response | Awaitable[httpx2.Response]:
        path = request.url.path.removeprefix("/v1")
        self.asked.append((request.method, path))
        self.parameters.append(dict(request.url.params))
        self.time_limits.append(request.extensions["timeout"])
        self.signed_in_as.append(request.headers["Authorization"])
        answer = self.answers.get(path, httpx2.Response(204))
        if callable(answer) and not isinstance(answer, httpx2.Response):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, Awaitable):
            return answer
        return httpx2.Response(
            answer.status_code, content=answer.content, headers=answer.headers
        )

    def accounts(self, request: httpx2.Request) -> httpx2.Response:
        """The token endpoint, which renews every sign-in that isn't ``refused``."""
        refresh_token = dict(parse_qsl(request.content.decode()))["refresh_token"]
        self.refreshed_with.append(refresh_token)
        if refresh_token in self.refused:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        return httpx2.Response(
            200, json={"access_token": "renewed-token", "expires_in": 3600}
        )


@pytest.fixture(autouse=True)
def spotify(monkeypatch: pytest.MonkeyPatch) -> Spotify:
    service = Spotify()
    monkeypatch.setattr(
        http_client,
        "make_spotify_client",
        lambda auth: httpx2.AsyncClient(
            base_url=http_client.SPOTIFY_API_BASE,
            auth=auth,
            transport=httpx2.MockTransport(service),
            timeout=30.0,
        ),
    )
    monkeypatch.setattr(
        auth,
        "make_spotify_auth_client",
        lambda: httpx2.AsyncClient(
            base_url=http_client.SPOTIFY_ACCOUNTS_BASE,
            transport=httpx2.MockTransport(service.accounts),
        ),
    )
    return service


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The clock of the pause after a 429. Nothing is held from another test."""
    now = [1000.0]
    monkeypatch.setattr(
        player,
        "_limiter",
        ConnectorRateLimiter(rate_per_second=None, clock=lambda: now[0]),
    )
    token_storage._held.clear()
    return now


# With the account's name and id, no card asks Spotify's real server for them.
ACCOUNT = StoredToken(account_name="testuser", extra_data={"account_id": "account"})


async def sign_in(
    user_id: str = TEST_USER_ID,
    scope: str = PLAYER_SCOPES,
    *,
    grant: str = "refresh",
    ends_in: int = 3600,
) -> None:
    await get_token_storage().save_token(
        "spotify",
        user_id,
        StoredToken(
            access_token=f"token-of-{user_id}",
            refresh_token=grant,
            expires_at=int(time.time()) + ends_in,
            scope=f"{SCOPES} {scope}",
            **ACCOUNT,
        ),
    )


async def sign_in_with_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another process writes the sign-in, and this one doesn't hear of it."""
    with monkeypatch.context() as other_process:
        other_process.setattr(token_storage, "count_write", lambda *_: None)
        await sign_in(grant="new")


@pytest.fixture
async def signed_in(client: httpx2.AsyncClient) -> None:
    await sign_in()


@pytest.fixture
def database_use() -> Iterator[list[str]]:
    """Each connection that the app takes, and each statement that it sends."""
    use: list[str] = []
    engine = get_engine().sync_engine

    def on_checkout(*_: object) -> None:
        use.append("connection")

    def on_statement(_c: object, _k: object, statement: str, *_: object) -> None:
        use.append(statement)

    event.listen(engine, "checkout", on_checkout)
    event.listen(engine, "before_cursor_execute", on_statement)
    yield use
    event.remove(engine, "checkout", on_checkout)
    event.remove(engine, "before_cursor_execute", on_statement)


async def read(client: httpx2.AsyncClient) -> dict[str, object]:
    response = await client.get("/api/v1/now-playing")
    assert response.status_code == 200
    return response.json()


async def steer(
    client: httpx2.AsyncClient, action: str, body: dict[str, int] | None = None
) -> dict[str, object]:
    response = await client.post(f"/api/v1/now-playing/{action}", json=body)
    assert response.status_code == 200
    return response.json()


@pytest.mark.usefixtures("signed_in")
class TestRead:
    async def test_a_song_that_plays(self, client: httpx2.AsyncClient):
        assert await read(client) == {
            "state": "playing",
            "service": "spotify",
            "service_label": "Spotify",
            "item": {
                "kind": "song",
                "title": "Airbag",
                "artists": ["Radiohead"],
                "image_url": None,
                "duration_ms": 284_000,
                "url": f"https://open.spotify.com/track/{SONG_ID}",
                "song_id": SONG_ID,
            },
            "progress_ms": 12_000,
            "blocked_actions": ["previous", "resume"],
            "message": None,
            "retry_after_seconds": None,
        }

    @pytest.mark.parametrize(
        ("answer", "state", "message", "wait"),
        [
            (
                httpx2.Response(200, json=PLAYING | {"is_playing": False}),
                "paused",
                None,
                None,
            ),
            (httpx2.Response(204), "nothing", None, None),
            (
                httpx2.Response(200, json={"is_playing": False, "item": None}),
                "nothing",
                None,
                None,
            ),
            (httpx2.Response(404), "nothing", None, None),
            (
                httpx2.Response(403),
                "refused",
                "Spotify doesn't show mixd what plays on this account.",
                None,
            ),
            (
                QUOTA,
                "unavailable",
                "Spotify takes no requests from mixd right now.",
                600,
            ),
            (httpx2.Response(502), "unavailable", "Spotify gave no answer.", None),
            (SILENCE, "unavailable", "Spotify gave no answer.", None),
            (NO_WAY_THERE, "unavailable", "Spotify gave no answer.", None),
            (
                httpx2.Response(200, text="<html>"),
                "unavailable",
                "Spotify gave no answer.",
                None,
            ),
        ],
        ids=[
            "paused",
            "204",
            "null",
            "404",
            "403",
            "quota",
            "502",
            "timeout",
            "no connection",
            "unreadable",
        ],
    )
    async def test_each_answer_is_a_state(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        answer: Answer,
        state: str,
        message: str | None,
        wait: int | None,
    ):
        spotify.answers["/me/player/currently-playing"] = answer

        now = await read(client)

        assert (now["state"], now["message"], now["retry_after_seconds"]) == (
            state,
            message,
            wait,
        )
        assert len(spotify.asked) == 1

    async def test_a_second_read_leaves_the_database_asleep(
        self, client: httpx2.AsyncClient, spotify: Spotify, database_use: list[str]
    ):
        _ = await read(client)
        assert database_use
        database_use.clear()

        assert (await read(client))["state"] == "playing"

        assert database_use == []
        assert len(spotify.asked) == 2

    async def test_a_renewed_sign_in_leaves_the_database_asleep_too(
        self, client: httpx2.AsyncClient, spotify: Spotify, database_use: list[str]
    ):
        """An hour into an open tab, the access token runs out."""
        await sign_in(ends_in=-10)
        _ = await read(client)
        _ = await read(client)
        database_use.clear()

        assert (await read(client))["state"] == "playing"

        assert database_use == []
        assert spotify.refreshed_with == ["refresh"]
        assert spotify.signed_in_as == ["Bearer renewed-token"] * 3

    async def test_a_sign_in_that_the_cli_replaced_ends_at_the_first_401(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        monkeypatch: pytest.MonkeyPatch,
    ):
        _ = await read(client)
        await sign_in_with_the_cli(monkeypatch)
        spotify.refused = {"refresh"}
        spotify.answers["/me/player/currently-playing"] = iter([
            httpx2.Response(401),
            httpx2.Response(204),
            httpx2.Response(204),
        ]).__next__

        states = [(await read(client))["state"] for _ in range(2)]

        assert states == ["nothing", "nothing"]
        # The stored one counts, and nobody asks for a renewal of the old one.
        assert spotify.refreshed_with == []

    async def test_a_sign_in_that_does_not_work_is_read_again_each_time(
        self, client: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ):
        """The user can mend it in the CLI, and this process doesn't hear of it."""
        await sign_in(scope="")
        assert (await read(client))["state"] == "scope_missing"

        await sign_in_with_the_cli(monkeypatch)

        assert (await read(client))["state"] == "playing"

    async def test_podcasts_are_asked_for_too(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        """Without this, Spotify names no episode."""
        _ = await read(client)

        assert spotify.parameters == [{"additional_types": "track,episode"}]

    async def test_a_disconnect_counts_at_the_next_read(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        _ = await read(client)
        _ = await client.delete("/api/v1/connectors/spotify/token")
        spotify.asked.clear()

        now = await read(client)

        assert (now["state"], spotify.asked) == ("not_connected", [])
        assert not token_storage._held
        assert now["message"] == (
            "Spotify is not connected. Connect it in Settings → Integrations."
        )

    async def test_no_user_is_asked_for_with_the_sign_in_of_another(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        _ = await read(client)

        async with client_for("somebody-else") as other:
            assert (await read(other))["state"] == "not_connected"
            await sign_in("somebody-else")
            _ = await read(other)
        _ = await read(client)

        assert spotify.signed_in_as == [
            f"Bearer token-of-{user}"
            for user in (TEST_USER_ID, "somebody-else", TEST_USER_ID)
        ]

    async def test_a_quota_that_is_used_up_stops_the_requests_of_every_user(
        self, client: httpx2.AsyncClient, spotify: Spotify, clock: list[float]
    ):
        await sign_in("somebody-else")
        spotify.answers["/me/player/currently-playing"] = QUOTA
        _ = await read(client)
        clock[0] += 599.5

        async with client_for("somebody-else") as other:
            now = await read(other)
            skip = await steer(other, "next")

            assert (now["state"], now["retry_after_seconds"]) == ("unavailable", 1)
            assert (skip["outcome"], skip["retry_after_seconds"]) == ("unavailable", 1)
            assert len(spotify.asked) == 1

            clock[0] += 0.5
            spotify.answers["/me/player/currently-playing"] = httpx2.Response(204)
            assert (await read(other))["state"] == "nothing"


class TestSignInWithoutThePlayer:
    async def test_a_sign_in_from_before_asks_for_the_permission(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        await sign_in(scope="")

        now = await read(client)
        skip = await steer(client, "next")

        assert (now["state"], skip["outcome"]) == ("scope_missing", "scope_missing")
        assert now["message"] == (
            "Spotify needs a new permission for this. Reconnect it in Settings → "
            "Integrations."
        )
        assert spotify.asked == []

    async def test_its_card_stays_connected_and_its_syncs_still_run(
        self, client: httpx2.AsyncClient
    ):
        await sign_in(scope="")

        cards = (await client.get("/api/v1/connectors")).json()
        targets = (await client.get("/api/v1/sync/targets")).json()["data"]

        assert {c["name"]: c["status"] for c in cards}["spotify"] == "connected"
        connections = {t["id"]: t["connection"] for t in targets}
        assert connections["spotify:likes"] == "usable"
        assert connections["spotify:plays"] == "usable"


@pytest.mark.usefixtures("signed_in")
class TestSteer:
    @pytest.mark.parametrize(
        ("action", "body", "sent", "parameters"),
        [
            ("pause", None, ("PUT", "/me/player/pause"), {}),
            ("resume", None, ("PUT", "/me/player/play"), {}),
            ("next", None, ("POST", "/me/player/next"), {}),
            ("previous", None, ("POST", "/me/player/previous"), {}),
            (
                "seek",
                {"position_ms": 42_000},
                ("PUT", "/me/player/seek"),
                {"position_ms": "42000"},
            ),
        ],
    )
    async def test_each_action_reaches_the_player(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        action: str,
        body: dict[str, int] | None,
        sent: tuple[str, str],
        parameters: dict[str, str],
    ):
        assert await steer(client, action, body) == {
            "outcome": "done",
            "message": None,
            "retry_after_seconds": None,
        }
        assert spotify.asked == [sent]
        assert spotify.parameters == [parameters]

    async def test_an_action_waits_five_seconds_at_most(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        """An import waits longer for Spotify, but here the user looks on."""
        _ = await steer(client, "next")

        (limits,) = spotify.time_limits
        assert limits == dict.fromkeys(("connect", "read", "write", "pool"), 5.0)

    async def test_an_action_that_is_not_taken_did_nothing(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        """Spotify answers 401 to the renewed token as well."""
        spotify.answers["/me/player/next"] = httpx2.Response(401)

        result = await steer(client, "next")

        assert (result["outcome"], result["message"]) == (
            "unavailable",
            "Spotify takes no requests from mixd right now.",
        )
        assert spotify.asked == [("POST", "/me/player/next")] * 2
        assert spotify.refreshed_with == ["refresh"]

    async def test_an_action_that_the_token_endpoint_ends_did_nothing(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await sign_in(ends_in=-10)
        monkeypatch.setattr(spotify, "accounts", lambda _: httpx2.Response(503))

        result = await steer(client, "next")

        assert (result["outcome"], result["message"]) == ("unavailable", NOT_SENT)
        assert spotify.asked == []

    @pytest.mark.parametrize(
        ("ends_in", "sent"),
        [(-10, 0), (3600, 1)],
        ids=["the token has run out", "the player refuses the token"],
    )
    async def test_an_action_that_waits_too_long_for_a_token_is_not_sent(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        monkeypatch: pytest.MonkeyPatch,
        ends_in: int,
        sent: int,
    ):
        """The user has pressed again by then. The renewal goes on for the next press."""
        await sign_in(ends_in=ends_in)
        spotify.answers["/me/player/next"] = httpx2.Response(401)
        monkeypatch.setattr(spotify_client, "PLAYER_DEADLINE_SECONDS", 0.2)
        renews_now = asyncio.Event()
        accounts = spotify.accounts

        async def renew_late(request: httpx2.Request) -> httpx2.Response:
            _ = await renews_now.wait()
            return accounts(request)

        monkeypatch.setattr(spotify, "accounts", renew_late)

        result = await steer(client, "next")

        assert (result["outcome"], result["message"]) == ("unavailable", NOT_SENT)
        monkeypatch.setattr(spotify_client, "PLAYER_DEADLINE_SECONDS", 10)
        renews_now.set()
        _ = await asyncio.wait(oauth._renewals)
        assert (await steer(client, "pause"))["outcome"] == "done"
        assert spotify.asked == [("POST", "/me/player/next")] * sent + [
            ("PUT", "/me/player/pause")
        ]
        assert spotify.signed_in_as[-1] == "Bearer renewed-token"
        assert spotify.refreshed_with == ["refresh"]

    async def test_an_action_that_the_player_has_when_time_runs_out_may_have_worked(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        monkeypatch: pytest.MonkeyPatch,
    ):
        async def never() -> httpx2.Response:
            return await asyncio.get_running_loop().create_future()

        monkeypatch.setattr(spotify_client, "PLAYER_DEADLINE_SECONDS", 0.2)
        spotify.answers["/me/player/next"] = never

        result = await steer(client, "next")

        assert (result["outcome"], result["message"]) == (
            "no_answer",
            "Spotify gave no answer. It may have worked.",
        )
        assert spotify.asked == [("POST", "/me/player/next")]

    async def test_a_seek_needs_a_position(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        response = await client.post("/api/v1/now-playing/seek")

        assert (response.status_code, spotify.asked) == (400, [])

    @pytest.mark.parametrize(
        ("answer", "outcome", "message"),
        [
            (
                httpx2.Response(404),
                "no_device",
                "Spotify isn't active on any of your devices. Start a song there first.",
            ),
            (
                httpx2.Response(403),
                "cannot_control",
                "Spotify can't control this device.",
            ),
            (SILENCE, "no_answer", "Spotify gave no answer. It may have worked."),
            (
                httpx2.Response(502),
                "no_answer",
                "Spotify gave no answer. It may have worked.",
            ),
            (NO_WAY_THERE, "unavailable", NOT_SENT),
            (QUOTA, "unavailable", "Spotify takes no requests from mixd right now."),
        ],
        ids=["404", "403", "timeout", "502", "no connection", "quota"],
    )
    async def test_an_action_that_fails_says_how(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        answer: Answer,
        outcome: str,
        message: str,
    ):
        spotify.answers["/me/player/next"] = answer

        result = await steer(client, "next")

        assert (result["outcome"], result["message"]) == (outcome, message)
        assert spotify.asked == [("POST", "/me/player/next")]


_STORED = ("tracks", "connector_tracks", "track_mappings", "track_tags", "albums")


async def rows() -> dict[str, int]:
    """How many rows the user has in each table that a song touches."""
    counts: dict[str, int] = {}
    with user_context(TEST_USER_ID):
        async with get_session() as session:
            for table in _STORED:
                count = select(func.count()).select_from(metadata.tables[table])
                counts[table] = (await session.execute(count)).scalar_one()
    return counts


async def find(client: httpx2.AsyncClient, song_id: str = SONG_ID) -> object:
    response = await client.get(
        "/api/v1/now-playing/track", params={"service": "spotify", "song_id": song_id}
    )
    assert response.status_code == 200
    return response.json()["track"]


async def mark(
    client: httpx2.AsyncClient, song_id: str = SONG_ID, **mark: str
) -> httpx2.Response:
    return await client.post(
        "/api/v1/now-playing/track",
        json={"service": "spotify", "song_id": song_id, **mark},
    )


async def marked(
    client: httpx2.AsyncClient, song_id: str = SONG_ID, **kind: str
) -> dict[str, object]:
    """The track after a mark."""
    response = await mark(client, song_id, **kind)
    assert response.status_code == 200
    return response.json()["track"]


@pytest.mark.usefixtures("signed_in")
class TestTheLibrarysTrack:
    async def test_a_song_that_is_only_shown_is_not_stored(
        self, client: httpx2.AsyncClient
    ):
        _ = await read(client)

        assert await find(client) is None
        assert await rows() == dict.fromkeys(_STORED, 0)

    async def test_the_first_mark_brings_the_song_in_and_the_second_finds_it(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        first = await marked(client, tag="mood:rainy")
        spotify.asked.clear()
        second = await marked(client, preference="star")

        assert first["tags"] == ["mood:rainy"]
        assert second == {
            "id": first["id"],
            "title": "Airbag",
            "preference": "star",
            "tags": ["mood:rainy"],
        }
        assert await find(client) == second
        assert (await rows())["tracks"] == 1
        # The library knows the id now, so nobody asks Spotify.
        assert spotify.asked == []

    async def test_a_mark_says_what_was_there_before_it(
        self, client: httpx2.AsyncClient
    ):
        """The page can hold an older answer, and its Undo restores what was there."""
        befores = [
            (await mark(client, **kind)).json()["before"]
            for kind in (
                {"preference": "star"},
                {"preference": "nah"},
                {"tag": "mood:rainy"},
                {"tag": "Mood:Rainy"},
            )
        ]

        assert befores == [
            {"preference": None, "tags": []},
            {"preference": "star", "tags": []},
            {"preference": "nah", "tags": []},
            {"preference": "nah", "tags": ["mood:rainy"]},
        ]

    async def test_a_song_under_another_id_is_the_same_song(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        first = await marked(client, tag="mood:rainy")
        reissue = "reissue".ljust(22, "0")
        spotify.answers["/tracks"] = httpx2.Response(
            200, json={"tracks": [SONG | {"id": reissue}]}
        )
        before = await rows()

        shown = await find(client, reissue)
        after_the_look = await rows()
        rated = await marked(client, reissue, preference="yah")

        assert shown == first
        assert after_the_look == before
        assert (rated["id"], rated["tags"]) == (first["id"], ["mood:rainy"])
        assert (await rows())["tracks"] == 1

    async def test_two_marks_at_once_make_one_track(self, client: httpx2.AsyncClient):
        tag, rating = await asyncio.gather(
            marked(client, tag="mood:rainy"), marked(client, preference="star")
        )

        assert tag["id"] == rating["id"]
        assert (await rows())["tracks"] == 1
        track = await find(client)
        assert isinstance(track, dict)
        assert (track["tags"], track["preference"]) == (["mood:rainy"], "star")

    async def test_a_mark_that_fails_leaves_no_song_behind(
        self, client: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ):
        from src.infrastructure.persistence.repositories.track.tags import (
            TrackTagRepository,
        )

        async def fail(*_: object, **__: object) -> None:
            raise RuntimeError("the tag can't be stored")

        monkeypatch.setattr(TrackTagRepository, "add_events", fail)

        with pytest.raises(RuntimeError):
            _ = await mark(client, tag="mood:rainy")

        assert await rows() == dict.fromkeys(_STORED, 0)

    @pytest.mark.parametrize(
        ("answer", "status"),
        [
            (httpx2.Response(400), 503),
            (httpx2.Response(200, json={"tracks": [None]}), 404),
        ],
        ids=["no answer", "no such song"],
    )
    async def test_a_song_that_spotify_says_nothing_about_stores_nothing(
        self, client: httpx2.AsyncClient, spotify: Spotify, answer: Answer, status: int
    ):
        spotify.answers["/tracks"] = answer

        response = await mark(client, tag="mood:rainy")

        assert response.status_code == status
        assert response.json()["error"]["message"]
        assert await rows() == dict.fromkeys(_STORED, 0)

    @pytest.mark.parametrize(
        "marks", [{}, {"tag": "mood:rainy", "preference": "star"}], ids=["none", "two"]
    )
    async def test_a_request_has_one_mark(
        self, client: httpx2.AsyncClient, spotify: Spotify, marks: dict[str, str]
    ):
        response = await mark(client, **marks)

        assert (response.status_code, spotify.asked) == (400, [])
        assert await rows() == dict.fromkeys(_STORED, 0)

    async def test_the_user_does_not_wait_for_every_retry(
        self,
        client: httpx2.AsyncClient,
        spotify: Spotify,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """An import asks Spotify again for a minute; a click can't wait that long."""
        monkeypatch.setattr(playing_track, "SONG_TIMEOUT_SECONDS", 0.2)
        spotify.answers["/tracks"] = httpx2.Response(503)

        response = await mark(client, tag="mood:rainy")

        assert response.status_code == 503
        assert response.json()["error"]["message"] == (
            "Spotify gave no answer about this song. Try again."
        )
        assert spotify.asked == [("GET", "/tracks")]

    async def test_no_transaction_is_open_while_spotify_is_asked(
        self, client: httpx2.AsyncClient, spotify: Spotify
    ):
        in_use: list[int] = []

        def answer() -> httpx2.Response:
            in_use.append(get_engine().pool.checkedout())
            return httpx2.Response(200, json={"tracks": [SONG]})

        spotify.answers["/tracks"] = answer

        _ = await find(client)
        _ = await mark(client, tag="mood:rainy")

        assert in_use == [0, 0]
