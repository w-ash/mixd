"""A workflow's playlist in Apple Music, from the step down to Apple's API.

Nothing can be taken out of a playlist there, so each case is about a wrong write that
would stay.
"""

import httpx2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.runner import execute_use_case
from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.service_links import PlaylistPlace
from src.application.use_cases.import_connector_playlist_as_canonical import (
    run_import_connector_playlists_as_canonical,
)
from src.application.use_cases.list_connector_playlists import (
    ConnectorPlaylistView,
    run_list_connector_playlists,
)
from src.application.use_cases.list_playlist_links import (
    ListPlaylistLinksCommand,
    ListPlaylistLinksUseCase,
)
from src.application.workflows.context import create_workflow_context
from src.application.workflows.engine import executor
from src.application.workflows.nodes.destination import (
    create_playlist,
    update_playlist,
)
from src.application.workflows.nodes.source import playlist_source
from src.domain.entities.playlist import Playlist
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.entities.track import Track, TrackList
from src.domain.entities.workflow import WorkflowDef, WorkflowTaskDef
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorSyncError,
    TooManyNewSongsError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from src.infrastructure.connectors.apple import playlists as apple_playlists
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.database.db_connection import get_session
from src.infrastructure.persistence.database.user_context import user_context
from src.infrastructure.persistence.repositories.playlist.core import (
    PlaylistRepository,
)
from tests.fixtures.factories import make_connector_track
from tests.fixtures.service_playlists import SERVICE_PLAYLISTS, RemotePlaylists
from tests.fixtures.tenants import TEST_USER_ID

pytestmark = pytest.mark.usefixtures("empty_database")


@pytest.fixture
def apple(monkeypatch: pytest.MonkeyPatch) -> RemotePlaylists:
    """The user's Apple Music account."""
    remote = RemotePlaylists({"p.1": ["100"]})
    connectors = discover_connectors()
    config = connectors["apple"] | {
        "factory": lambda: SERVICE_PLAYLISTS["apple"](remote)
    }
    registry = connectors | {"apple": config}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    return remote


async def _library(remote: RemotePlaylists, *song_ids: str) -> list[Track]:
    """The user's songs in mixd, known under Apple's ids."""
    records = [
        make_connector_track(
            song_id,
            "apple",
            title=f"Song {song_id}",
            artist="Radiohead",
            isrc=remote.isrc(song_id),
            duration_ms=200_000,
        )
        for song_id in song_ids
    ]

    async def ingest(uow: UnitOfWorkProtocol) -> list[Track]:
        async with uow:
            songs = await TrackResolutionService().ingest(
                "apple", records, uow, user_id=TEST_USER_ID
            )
            await uow.commit()
            return songs

    return await execute_use_case(ingest, user_id=TEST_USER_ID)


@pytest.fixture
def no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the code that waits for Apple go on at once."""

    async def sleep(_: float) -> None:
        return None

    monkeypatch.setattr(apple_playlists.asyncio, "sleep", sleep)


_SIXTY = [str(n) for n in range(100, 160)]


async def _step(node, songs: list[Track], **config: object):
    """Run one destination step on these songs."""
    context = {
        "workflow_context": create_workflow_context(user_id=TEST_USER_ID),
        "tracklist": TrackList(tracks=songs),
    }
    result = await node(context, {"connector": "apple", **config})
    return result.get("node_details", {}).get("playlist_changes")


async def test_a_second_run_adds_only_what_is_new(apple: RemotePlaylists):
    """Also where Apple shows a song under another id than the one it was sent."""
    apple.shown_as = {"102": "902"}
    apple.isrcs = {"902": apple.isrc("102")}
    songs = await _library(apple, "101", "102", "103")
    step = {"playlist_id": "p.1", "append": True}

    await _step(update_playlist, songs[:2], **step)
    assert apple.songs["p.1"] == ["100", "101", "902"]

    changes = await _step(update_playlist, songs, **step)

    assert apple.songs["p.1"] == ["100", "101", "902", "103"]
    assert [song["title"] for song in changes["tracks_added"]] == ["Song 103"]


@pytest.mark.parametrize(
    ("node", "config"),
    [
        (update_playlist, {"playlist_id": "p.1", "append": True}),
        (create_playlist, {"name": "Mix"}),
    ],
    ids=["update", "create"],
)
async def test_a_step_above_its_limit_writes_nothing(
    apple: RemotePlaylists, node, config: dict[str, object]
):
    songs = await _library(apple, "101", "102", "103")

    with pytest.raises(TooManyNewSongsError, match="3 new songs to Apple Music"):
        await _step(node, songs, **config, max_new_songs=2)
    assert apple.writes == []

    await _step(node, songs, **config, max_new_songs=3)
    assert "add" in apple.writes


async def test_a_new_playlist_gets_the_songs_that_apple_still_has(
    apple: RemotePlaylists,
):
    apple.gone = frozenset({"102"})
    songs = await _library(apple, "101", "102", "103")

    changes = await _step(create_playlist, songs, name="Mix")

    assert list(apple.names.values()) == ["Mix"]
    [playlist_id] = apple.names
    assert apple.songs[playlist_id] == ["101", "103"]
    assert [song["title"] for song in changes["tracks_missing"]] == ["Song 102"]


async def test_an_entry_that_is_no_catalog_song_keeps_its_place(
    apple: RemotePlaylists, db_session: AsyncSession
):
    """Stored as a song of Apple's, its library id would go out as a catalog id."""
    apple.songs["p.1"] = ["101", "i.own", "102"]

    [outcome] = (
        await run_import_connector_playlists_as_canonical(
            TEST_USER_ID, "apple", [ConnectorPlaylistIdentifier("p.1")]
        )
    ).succeeded

    async def read(uow: UnitOfWorkProtocol) -> Playlist:
        async with uow:
            return await uow.get_playlist_repository().get_playlist_by_id(
                outcome.canonical_playlist_id, user_id=TEST_USER_ID
            )

    playlist = await execute_use_case(read, user_id=TEST_USER_ID)
    assert [
        entry.track.title if entry.track else entry.connector_track_ref.title
        for entry in playlist.entries
    ] == ["Song 101", "Song i.own", "Song 102"]
    assert playlist.unresolved_count == 1
    stored = await db_session.scalars(
        text(
            "SELECT connector_track_identifier FROM connector_tracks"
            " WHERE connector_name = 'apple' ORDER BY 1"
        )
    )
    assert stored.all() == ["101", "102"]


class TestAWriteThatBreaksOff:
    """The user reads what is in Apple Music now. Only they can take it out."""

    async def test_a_sign_in_that_ends_after_the_first_songs(
        self, apple: RemotePlaylists
    ):
        songs = await _library(apple, *(str(n) for n in range(101, 231)))

        def signed_out(request: httpx2.Request) -> httpx2.Response | None:
            if "add" in apple.writes and "/me/" in request.url.path:
                return httpx2.Response(403, json={"errors": [{"code": "40300"}]})
            return None

        apple.intercept = signed_out

        with pytest.raises(ConnectorAuthRequiredError) as ended:
            await _step(create_playlist, songs, name="Mix", max_new_songs=130)

        told = str(ended.value)
        assert "100 of 130 songs were added to 'Mix'." in told
        assert "Running this again makes a second one." in told
        assert "Reconnect it in Settings" in told

    @pytest.mark.usefixtures("no_pauses")
    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(httpx2.Response(200, text="<html>"), id="html"),
            pytest.param(httpx2.Response(200, json={"x": 1}), id="no data"),
        ],
    )
    async def test_an_unreadable_look_after_the_songs(
        self, apple: RemotePlaylists, answer: httpx2.Response
    ):
        songs = await _library(apple, *_SIXTY)

        def garbled(request: httpx2.Request) -> httpx2.Response | None:
            looks = request.method == "GET" and request.url.path.endswith("/tracks")
            return answer if looks and "add" in apple.writes else None

        apple.intercept = garbled

        with pytest.raises(
            ConnectorSyncError,
            match=r"60 of 60 songs were added to 'Mix', then .* second one",
        ):
            await _step(create_playlist, songs, name="Mix")

    async def test_the_time_limit_of_the_step(
        self, apple: RemotePlaylists, monkeypatch: pytest.MonkeyPatch
    ):
        songs = await _library(apple, *_SIXTY)
        apple.late = 99
        monkeypatch.setitem(executor._CATEGORY_TIMEOUTS, "destination", 2)
        run_node = executor.execute_node

        async def node(node_type: str, context: dict, config: dict):
            if node_type == "source.played_tracks":
                return {"tracklist": TrackList(tracks=songs)}
            return await run_node(node_type, context, config)

        monkeypatch.setattr(executor, "execute_node", node)
        steps = [
            WorkflowTaskDef(id="s", type="source.played_tracks", config={}),
            WorkflowTaskDef(
                id="d",
                type="destination.create_playlist",
                config={"name": "Mix", "connector": "apple"},
                upstream=["s"],
            ),
        ]
        flow = executor.build_flow(
            WorkflowDef(id="w", name="w", tasks=steps), user_id=TEST_USER_ID
        )

        with pytest.raises(TimeoutError) as ended:
            await flow()

        told = str(ended.value)
        assert "exceeded 2s timeout. 60 of 60 songs were added to 'Mix'." in told
        assert "Running this again makes a second one." in told

    async def test_mixd_cant_store_the_playlist_that_it_created(
        self, apple: RemotePlaylists, monkeypatch: pytest.MonkeyPatch
    ):
        songs = await _library(apple, "101")

        async def fail(*_: object, **__: object) -> None:
            raise RuntimeError("SELECT secret FROM somewhere")

        monkeypatch.setattr(PlaylistRepository, "save_playlist", fail)

        with pytest.raises(ConnectorSyncError) as ended:
            await _step(create_playlist, songs, name="Mix")

        told = str(ended.value)
        assert "0 of 1 songs were added to 'Mix', then mixd ran into an error" in told
        assert "SELECT" not in told
        assert "The playlist 'Mix' is there." in told

    @pytest.mark.usefixtures("no_pauses")
    async def test_a_lost_answer_says_to_look_first(self, apple: RemotePlaylists):
        """Apple may still show the old list to the next run."""
        songs = await _library(apple, *_SIXTY[1:31])
        apple.unanswered = frozenset({1})
        apple.late = 99

        with pytest.raises(
            ConnectorSyncError,
            match=r"Up to 30 more may be there\. Look at the playlist before you run",
        ):
            await _step(update_playlist, songs, playlist_id="p.1", append=True)


@pytest.mark.usefixtures("no_pauses")
class TestAppleNeedsAMoment:
    @pytest.mark.parametrize("readable", [True, False])
    async def test_a_new_playlist_that_takes_no_songs_yet(
        self, apple: RemotePlaylists, readable: bool
    ):
        """A 404 means that nothing was written, so the songs can go out again."""
        songs = await _library(apple, "101", "102")
        refusals = iter(range(3))

        def not_there_yet(request: httpx2.Request) -> httpx2.Response | None:
            path = request.url.path
            adds = request.method == "POST" and path.endswith("/tracks")
            looks = not readable and path.endswith("/p.new2")
            if (adds or looks) and next(refusals, None) is not None:
                return httpx2.Response(404, json={"errors": [{"status": "404"}]})
            return None

        apple.intercept = not_there_yet

        await _step(create_playlist, songs, name="Mix")

        assert apple.songs["p.new2"] == ["101", "102"]
        assert apple.writes == ["create", "add"]

    async def test_a_known_playlist_that_is_gone_gets_one_request(
        self, apple: RemotePlaylists
    ):
        songs = await _library(apple, "101")
        adds: list[str] = []

        def gone(request: httpx2.Request) -> httpx2.Response | None:
            if request.method != "POST":
                return None
            adds.append(request.url.path)
            return httpx2.Response(404, json={"errors": [{"status": "404"}]})

        apple.intercept = gone

        with pytest.raises(ConnectorSyncError, match=r"error \(404\)"):
            await _step(update_playlist, songs, playlist_id="p.1", append=True)
        assert len(adds) == 1

    async def test_two_equal_songs_of_which_apple_keeps_one(
        self, apple: RemotePlaylists
    ):
        """The copy never shows, however long mixd waits."""
        apple.keeps_one = True
        [first, second] = await _library(apple, "101", "102")

        await _step(create_playlist, [first, second, first], name="Mix")

        assert apple.songs["p.new2"] == ["101", "102"]


class TestAPlaylistWithoutSongs:
    """Apple answers 404 for its songs, as it does when it doesn't show them."""

    async def test_it_takes_new_ones(self, apple: RemotePlaylists):
        apple.songs["p.1"] = []
        songs = await _library(apple, "101")

        await _step(update_playlist, songs, playlist_id="p.1", append=True)

        assert apple.songs["p.1"] == ["101"]

    async def test_one_whose_first_songs_were_refused_takes_them_later(
        self, apple: RemotePlaylists
    ):
        songs = await _library(apple, "101")
        apple.refused = frozenset({2})
        with pytest.raises(ConnectorSyncError):
            await _step(create_playlist, songs, name="Mix")

        await _step(update_playlist, songs, playlist_id="p.new2", append=True)

        assert apple.songs["p.new2"] == ["101"]

    async def test_it_gets_none_while_mixd_knows_that_songs_are_there(
        self, apple: RemotePlaylists
    ):
        songs = await _library(apple, "101")
        await _step(update_playlist, songs, playlist_id="p.1", append=True)
        apple.songs["p.1"] = []
        apple.writes.clear()

        with pytest.raises(ConnectorSyncError, match=r"can't see the songs of 'p\.1'"):
            await _step(update_playlist, songs, playlist_id="p.1", append=True)

        assert apple.writes == []


class TestSongsThatShowLate:
    async def _in_mixd(self) -> int:
        async def count(uow: UnitOfWorkProtocol) -> int:
            async with uow:
                [playlist] = await uow.get_playlist_repository().list_all_playlists(
                    user_id=TEST_USER_ID
                )
                return playlist.track_count

        return await execute_use_case(count, user_id=TEST_USER_ID)

    async def _import(self) -> list[str]:
        batch = await run_import_connector_playlists_as_canonical(
            TEST_USER_ID, "apple", [ConnectorPlaylistIdentifier("p.new2")]
        )
        return [failure.message for failure in batch.failed]

    async def test_an_import_keeps_mixds_copy_and_says_so(self, apple: RemotePlaylists):
        songs = await _library(apple, *_SIXTY)
        await _step(create_playlist, songs, name="Mix")
        apple.songs["p.new2"] = apple.songs["p.new2"][:25]

        [told] = await self._import()

        assert told.startswith(
            "Apple Music doesn't show all songs of 'Mix' yet: 25 of 60."
        )
        assert await self._in_mixd() == 60

    async def test_a_source_step_goes_on_with_mixds_copy(self, apple: RemotePlaylists):
        songs = await _library(apple, *_SIXTY)
        await _step(create_playlist, songs, name="Mix")
        apple.songs["p.new2"] = apple.songs["p.new2"][:25]

        result = await playlist_source(
            {"workflow_context": create_workflow_context(user_id=TEST_USER_ID)},
            {"connector": "apple", "playlist_id": "p.new2"},
        )

        assert len(result["tracklist"].tracks) == 60
        assert await self._in_mixd() == 60

    async def test_songs_that_the_user_took_out_go_at_a_later_import(
        self, apple: RemotePlaylists
    ):
        songs = await _library(apple, *_SIXTY)
        await _step(create_playlist, songs, name="Mix")
        apple.songs["p.new2"] = apple.songs["p.new2"][:25]
        with user_context(TEST_USER_ID):
            async with get_session() as session:
                await session.execute(
                    text(
                        "UPDATE user_connector_playlists"
                        " SET written_at = written_at - interval '16 minutes'"
                    )
                )
                await session.commit()

        assert await self._import() == []
        assert await self._in_mixd() == 25


async def test_an_entry_without_a_name_is_still_the_song_that_it_names(
    apple: RemotePlaylists,
):
    apple.songs["p.1"] = ["101"]
    apple.nameless = frozenset({"101"})
    songs = await _library(apple, "101")

    await _step(update_playlist, songs, playlist_id="p.1", append=True)

    assert apple.songs["p.1"] == ["101"]


async def _signed_in(country: str) -> None:
    await get_token_storage().save_token(
        "apple",
        TEST_USER_ID,
        StoredToken(access_token="mut", extra_data={"storefront": country}),
    )


async def _rows() -> tuple[ConnectorPlaylistView, PlaylistPlace]:
    """What the lists of Apple's playlists and of the links say about the new one."""
    listed = await run_list_connector_playlists(
        TEST_USER_ID, "apple", force_refresh=True
    )
    [row] = [p for p in listed.playlists if p.name == "Mix"]

    async def links(uow: UnitOfWorkProtocol) -> PlaylistPlace:
        async with uow:
            [mine] = await uow.get_playlist_repository().list_all_playlists(
                user_id=TEST_USER_ID
            )
        result = await ListPlaylistLinksUseCase().execute(
            ListPlaylistLinksCommand(user_id=TEST_USER_ID, playlist_id=mine.id), uow
        )
        [place] = result.places.values()
        return place

    return row, await execute_use_case(links, user_id=TEST_USER_ID)


async def test_a_public_playlist_has_its_link_everywhere(apple: RemotePlaylists):
    """In the country of the user's account."""
    await _signed_in("nz")
    songs = await _library(apple, "101")

    changes = await _step(create_playlist, songs, name="Mix", public=True)

    link = "https://music.apple.com/nz/playlist/pl.u-new2"
    assert (changes["open_url"], changes["open_hint"]) == (link, None)
    row, place = await _rows()
    assert (row.open_url, row.open_hint) == (link, None)
    assert (place.open_url, place.open_hint) == (link, None)


async def test_a_public_playlist_is_not_called_private_without_a_country(
    apple: RemotePlaylists,
):
    """mixd can't complete its link, and the hint says why a private one has none."""
    songs = await _library(apple, "101")

    changes = await _step(create_playlist, songs, name="Mix", public=True)

    row, place = await _rows()
    assert (changes["open_url"], changes["open_hint"]) == (None, None)
    assert (row.open_url, row.open_hint) == (None, None)
    assert (place.open_url, place.open_hint) == (None, None)


async def test_a_private_playlist_says_where_it_is(apple: RemotePlaylists):
    songs = await _library(apple, "101", "102")

    made = await _step(create_playlist, songs[:1], name="Mix")
    [playlist_id] = apple.names
    grown = await _step(update_playlist, songs, playlist_id=playlist_id, append=True)

    assert apple.public == set()
    row, place = await _rows()
    for url, hint in (
        (made["open_url"], made["open_hint"]),
        (grown["open_url"], grown["open_hint"]),
        (row.open_url, row.open_hint),
        (place.open_url, place.open_hint),
    ):
        assert url is None
        assert "in your library under Playlists" in hint
