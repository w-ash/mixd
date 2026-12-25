"""Likes that travel in both directions, against the real like and song tables.

A connector that lists, takes and checks likes stands in for Apple Music and Tidal.
Spotify's import and Last.fm's export run over their real connectors.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.use_cases.export_likes import (
    ExportLikesCommand,
    ExportLikesUseCase,
    count_likes_to_send,
)
from src.application.use_cases.import_likes import (
    ImportLikesCommand,
    ImportLikesUseCase,
)
from src.application.use_cases.match_and_identify_tracks import (
    MatchAndIdentifyTracksCommand,
    MatchAndIdentifyTracksUseCase,
)
from src.application.workflows.nodes.enricher import make_liked_status_enricher
from src.domain.entities import OperationResult, TrackList
from src.domain.entities.likes import LikedSong
from src.domain.exceptions import ConnectorAuthRequiredError
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors._shared import connections
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_track, make_track
from tests.fixtures.connector_transport import FakeTokenStorage
from tests.fixtures.service_likes import (
    SERVICE_LIKES,
    FakeLikesService,
    RemoteLikes,
    fake_likes_config,
    isrc_of,
)
from tests.fixtures.tenants import TEST_USER_ID

LONG_AGO = datetime(2019, 5, 1, 12, tzinfo=UTC)

pytestmark = pytest.mark.usefixtures("signed_in")

type Install = Callable[..., FakeLikesService]


@pytest.fixture
def new_fm(monkeypatch: pytest.MonkeyPatch) -> Install:
    """Adds the service "newfm" to the registry."""

    def install(
        *, newest_first: bool = True, page_size: int = 50, by_id: bool = False
    ) -> FakeLikesService:
        service = FakeLikesService(page_size, by_id=by_id)
        config = fake_likes_config(service, newest_first=newest_first)
        registry = discover_connectors() | {"newfm": config}
        monkeypatch.setattr(discovery, "_connectors_cache", registry)
        return service

    return install


async def _import(
    session: AsyncSession, service: str = "newfm", **options
) -> OperationResult:
    return await ImportLikesUseCase().execute(
        ImportLikesCommand(user_id=TEST_USER_ID, connector=service, **options),
        get_unit_of_work(session),
    )


async def _export(session: AsyncSession, service: str = "newfm") -> OperationResult:
    return await ExportLikesUseCase().execute(
        ExportLikesCommand(user_id=TEST_USER_ID, connector=service),
        get_unit_of_work(session),
    )


async def _like_here(session: AsyncSession, *titles: str) -> None:
    """Songs that the user liked in mixd long ago."""
    uow = get_unit_of_work(session)
    songs = await uow.get_track_repository().save_tracks([
        make_track(
            title=title,
            isrc=isrc_of(title),
            duration_ms=200_000,
            connector_track_identifiers={},
        )
        for title in titles
    ])
    await uow.get_like_repository().save_track_likes_batch(
        [(song.id, "mixd", LONG_AGO) for song in songs], user_id=TEST_USER_ID
    )


async def _likes(session: AsyncSession) -> set[tuple[str, str, datetime]]:
    rows = await session.execute(
        text(
            "SELECT t.title, l.service, l.liked_at"
            " FROM track_likes l JOIN tracks t ON t.id = l.track_id"
        )
    )
    return {(row[0], row[1], row[2]) for row in rows}


async def _liked_on(session: AsyncSession, service: str) -> set[str]:
    return {title for title, place, _ in await _likes(session) if place == service}


async def test_an_export_after_an_import_sends_only_what_did_not_come_from_there(
    db_session: AsyncSession, new_fm: Install
):
    service = new_fm()
    await _like_here(db_session, "Older 1", "Older 2")
    service.like("From there", LONG_AGO)

    await _import(db_session)
    first = await _export(db_session)
    await _import(db_session)
    second = await _export(db_session)

    assert sorted(service.sent) == ["Older 1", "Older 2"]
    assert first.summary_metrics.get("exported") == 2
    assert second.summary_metrics.get("exported") == 0
    assert await _liked_on(db_session, "newfm") == {"From there", "Older 1", "Older 2"}


async def test_a_like_that_failed_is_sent_again_and_the_rest_is_not(
    db_session: AsyncSession, new_fm: Install
):
    service = new_fm()
    await _like_here(db_session, "Refused", "Taken")
    service.refuses = frozenset({"Refused"})
    await _export(db_session)
    service.refuses = frozenset()
    service.sent.clear()

    await _export(db_session)

    assert service.sent == ["Refused"]


async def test_a_like_behind_200_that_mixd_sent_is_found(
    db_session: AsyncSession, new_fm: Install
):
    service = new_fm()
    for number in range(150):
        service.like(f"Before {number}", LONG_AGO)
    await _import(db_session)

    service.like("The user's own", datetime.now(UTC))
    await _like_here(db_session, *(f"Sent {number}" for number in range(200)))
    await _export(db_session)
    service.asked.clear()
    await _import(db_session)

    assert "The user's own" in await _liked_on(db_session, "mixd")
    # The four pages that mixd filled, and the one where the old likes begin.
    assert service.asked == ["likes"] * 5


@pytest.mark.parametrize(
    "liked_at", [LONG_AGO, None], ids=["not newest first", "no dates"]
)
async def test_a_list_that_cant_say_where_to_stop_is_read_to_the_end(
    db_session: AsyncSession, new_fm: Install, liked_at: datetime | None
):
    service = new_fm(newest_first=liked_at is None, page_size=1)
    for title in ("One", "Two"):
        service.like(title, liked_at)
    await _import(db_session)
    service.likes.reverse()
    service.like("Three", liked_at)
    service.likes.reverse()

    await _import(db_session)

    assert await _liked_on(db_session, "mixd") == {"One", "Two", "Three"}


async def test_a_limit_ends_the_import_after_its_page_and_the_next_one_goes_on(
    db_session: AsyncSession, new_fm: Install
):
    service = new_fm(page_size=5)
    for number in range(20):
        service.like(f"Song {number}", LONG_AGO)

    first = await _import(db_session, max_imports=3)
    assert first.summary_metrics.get("imported") == 5
    assert service.asked == ["likes"]

    await _import(db_session, max_imports=10)
    assert len(await _liked_on(db_session, "mixd")) == 15

    await _import(db_session)
    assert len(await _liked_on(db_session, "mixd")) == 20


async def test_a_forced_import_reads_the_whole_list_again(
    db_session: AsyncSession, new_fm: Install
):
    service = new_fm(page_size=1)
    service.like("Creep", LONG_AGO)
    await _import(db_session)
    # The service lists an old like that it did not list before.
    service.likes.append(LikedSong(make_connector_track("late", "newfm"), LONG_AGO))

    await _import(db_session)
    assert "Song late" not in await _liked_on(db_session, "mixd")
    await _import(db_session, force=True)

    assert "Song late" in await _liked_on(db_session, "mixd")


@pytest.mark.parametrize("account_id", ["first", "second"])
async def test_an_account_is_read_from_its_first_like(
    db_session: AsyncSession,
    new_fm: Install,
    monkeypatch: pytest.MonkeyPatch,
    account_id: str,
):
    """The user can sign in with another account, whose likes nobody has read."""
    storage = FakeTokenStorage()
    monkeypatch.setattr(connections, "get_token_storage", lambda: storage)
    service = new_fm(page_size=1)
    service.like("Creep", LONG_AGO)
    storage.token = {"access_token": "at", "extra_data": {"account_id": "first"}}
    await _import(db_session)
    service.likes.append(LikedSong(make_connector_track("old", "newfm"), LONG_AGO))
    storage.token = {"access_token": "at", "extra_data": {"account_id": account_id}}

    await _import(db_session)

    is_read = "Song old" in await _liked_on(db_session, "mixd")
    assert is_read is (account_id == "second")


async def test_a_like_that_is_here_keeps_its_date(
    db_session: AsyncSession, new_fm: Install
):
    """Otherwise an old like becomes the latest one, when a second service has it."""
    service = new_fm()
    await _like_here(db_session, "Creep")
    service.like("Creep", LONG_AGO + timedelta(days=900))

    await _import(db_session)

    assert await _likes(db_session) == {
        ("Creep", "newfm", LONG_AGO + timedelta(days=900)),
        ("Creep", "mixd", LONG_AGO),
    }


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> RemoteLikes:
    """What the user likes on Spotify and Last.fm, behind the real connectors."""
    remote = RemoteLikes()
    registry = {
        name: config | {"factory": partial(SERVICE_LIKES[name], remote)}
        if name in SERVICE_LIKES
        else config
        for name, config in discover_connectors().items()
    }
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    return remote


async def test_spotifys_likes_come_in_once(
    db_session: AsyncSession, remote: RemoteLikes
):
    remote.liked = {"Lucky": LONG_AGO + timedelta(days=1), "Creep": LONG_AGO}
    expected = {
        (title, place, liked_at)
        for title, liked_at in remote.liked.items()
        for place in ("spotify", "mixd")
    }

    first = await _import(db_session, "spotify")
    assert await _likes(db_session) == expected
    second = await _import(db_session, "spotify")

    assert await _likes(db_session) == expected
    assert first.summary_metrics.get("imported") == 2
    assert second.summary_metrics.get("imported") == 0


async def test_likes_go_to_lastfm_once(db_session: AsyncSession, remote: RemoteLikes):
    await _like_here(db_session, "Lucky", "Creep")

    await _export(db_session, "lastfm")
    assert set(remote.liked) == {"Lucky", "Creep"}
    sent_at = dict(remote.liked)
    second = await _export(db_session, "lastfm")

    assert remote.liked == sent_at
    assert second.summary_metrics.get("exported") == 0
    assert await _liked_on(db_session, "lastfm") == {"Lucky", "Creep"}


async def test_a_song_without_an_artist_is_not_sent_by_name(
    db_session: AsyncSession, remote: RemoteLikes
):
    """Last.fm would love whatever it has under "Unknown"."""
    uow = get_unit_of_work(db_session)
    nameless = await uow.get_track_repository().save_track(
        make_track(title="Creep", artist="Unknown", connector_track_identifiers={})
    )
    await uow.get_like_repository().save_track_likes_batch(
        [(nameless.id, "mixd", None)], user_id=TEST_USER_ID
    )

    result = await _export(db_session, "lastfm")

    assert remote.liked == {}
    assert not result.is_failure
    assert result.summary_metrics.get("unsendable") == 1


async def test_a_like_that_was_taken_back_there_is_not_sent_again(
    db_session: AsyncSession, new_fm: Install
):
    service = new_fm()
    service.like("Taken back", LONG_AGO)
    await _import(db_session)
    service.likes.clear()

    marked = await _workflow_checks(db_session, service)
    await _export(db_session)

    assert marked == {"Taken back": False}
    assert service.sent == []
    assert await _liked_on(db_session, "newfm") == {"Taken back"}


async def _workflow_checks(
    session: AsyncSession, service: FakeLikesService
) -> dict[str, bool]:
    """Run the node that checks likes. Gives what it says about each song."""
    uow = get_unit_of_work(session)
    ids = (await session.scalars(text("SELECT id FROM tracks"))).all()
    songs = await uow.get_track_repository().find_tracks_by_ids(ids)
    workflow = MagicMock(user_id=TEST_USER_ID, execute_service=lambda work: work(uow))
    workflow.connectors.describe = discovery.describe_connector
    workflow.connectors.get_connector.return_value = service
    check = make_liked_status_enricher(discovery.describe_connector("newfm"))
    result = await check(
        {
            "tracklist": TrackList(tracks=list(songs.values())),
            "workflow_context": workflow,
        },
        {},
    )
    return {
        song.title: song.is_liked_on("newfm") for song in result["tracklist"].tracks
    }


async def _clocks(session: AsyncSession) -> set[tuple[str, str]]:
    """The songs that a service had no id for."""
    rows = await session.execute(
        text(
            "SELECT t.title, n.connector_name FROM resolution_negatives n"
            " JOIN tracks t ON t.id = n.candidate_track_id"
            " WHERE n.kind = 'not_on_service'"
        )
    )
    return {(row[0], row[1]) for row in rows}


async def _workflow_looks_up(session: AsyncSession, service: FakeLikesService) -> None:
    """What the enrichment of a workflow does for the songs of the library."""
    uow = get_unit_of_work(session)
    ids = (await session.scalars(text("SELECT id FROM tracks"))).all()
    songs = await uow.get_track_repository().find_tracks_by_ids(ids)
    await MatchAndIdentifyTracksUseCase().execute(
        MatchAndIdentifyTracksCommand(
            user_id=TEST_USER_ID,
            tracklist=TrackList(tracks=list(songs.values())),
            connector="newfm",
            connector_instance=service,
        ),
        uow,
    )


async def _to_send(session: AsyncSession, service: str = "newfm") -> int:
    counts = await count_likes_to_send(
        [service], get_unit_of_work(session), user_id=TEST_USER_ID
    )
    return counts[service]


class TestAServiceThatWantsItsOwnId:
    """It takes a like by its id of the song, which the export looks up first."""

    async def test_a_song_that_it_does_not_have_is_not_asked_for_at_each_run(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        service.lacks = frozenset({"Not there"})
        await _like_here(db_session, "Not there", "There")
        assert await _to_send(db_session) == 2

        first = await _export(db_session)

        assert sorted(service.looked_for) == ["Not there", "There"]
        assert service.sent == ["There"]
        assert first.summary_metrics.get("exported") == 1
        assert first.summary_metrics.get("unsendable") == 1
        assert not first.is_failure
        assert await _to_send(db_session) == 0

        service.looked_for.clear()
        await _export(db_session)
        await _workflow_looks_up(db_session, service)
        assert service.looked_for == []

        # Its clock is due, and the song came to the service since.
        service.lacks = frozenset()
        await db_session.execute(
            text(
                "UPDATE resolution_negatives"
                " SET check_again = now() - interval '1 minute'"
            )
        )
        await _export(db_session)

        assert service.looked_for == ["Not there"]
        assert await _liked_on(db_session, "newfm") == {"Not there", "There"}
        assert await _clocks(db_session) == set()

    async def test_a_workflow_that_did_not_find_a_song_spares_the_export_the_search(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        service.lacks = frozenset({"Not there"})
        await _like_here(db_session, "Not there")
        await _workflow_looks_up(db_session, service)
        service.looked_for.clear()

        await _export(db_session)

        assert service.looked_for == []

    async def test_a_song_that_was_found_keeps_its_id(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        service.refuses = frozenset({"Refused"})
        await _like_here(db_session, "Refused")
        await _export(db_session)
        service.looked_for.clear()

        await _export(db_session)

        assert service.sent == ["Refused", "Refused"]
        assert service.looked_for == []

    async def test_a_search_that_fails_says_nothing_about_the_song(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        service.search_error = RuntimeError("New FM is down")
        await _like_here(db_session, "Song")

        result = await _export(db_session)

        assert result.is_failure
        assert "New FM is down" in (result.failure_message or "")
        assert result.summary_metrics.get("unsendable") == 0
        assert await _clocks(db_session) == set()
        assert await _to_send(db_session) == 1

        service.search_error = None
        await _export(db_session)

        assert await _liked_on(db_session, "newfm") == {"Song"}

    async def test_a_refused_sign_in_ends_the_export_and_stores_nothing(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        service.search_error = ConnectorAuthRequiredError("newfm", label="New FM")
        await _like_here(db_session, "Song")

        with pytest.raises(ConnectorAuthRequiredError, match="Reconnect"):
            await _export(db_session)

        assert service.sent == []
        assert await _liked_on(db_session, "newfm") == set()
        assert await _clocks(db_session) == set()


async def test_a_search_that_missed_holds_back_no_like_that_goes_by_name(
    db_session: AsyncSession, new_fm: Install
):
    """Else a daily workflow would renew the clock, and the like would never go."""
    service = new_fm()
    service.lacks = frozenset({"Song"})
    await _like_here(db_session, "Song")
    await _workflow_looks_up(db_session, service)
    assert await _clocks(db_session) == {("Song", "newfm")}
    assert await _to_send(db_session) == 1

    await _export(db_session)

    assert service.sent == ["Song"]
