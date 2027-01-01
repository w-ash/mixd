"""Likes that travel in both directions, against the real like and song tables.

A connector that lists, takes and checks likes stands in for Apple Music and Tidal.
Spotify's import and Last.fm's export run over their real connectors.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from unittest.mock import MagicMock

import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.use_cases.enrich_tracks import (
    EnrichmentConfig,
    EnrichTracksCommand,
    EnrichTracksUseCase,
)
from src.application.use_cases.export_likes import (
    ExportLikesCommand,
    ExportLikesUseCase,
    count_exports,
)
from src.application.use_cases.import_likes import (
    ImportLikesCommand,
    ImportLikesUseCase,
)
from src.application.use_cases.match_and_identify_tracks import (
    MatchAndIdentifyTracksCommand,
    MatchAndIdentifyTracksResult,
    MatchAndIdentifyTracksUseCase,
)
from src.application.use_cases.unreject_mapping_candidate import (
    UnrejectMappingCandidateCommand,
    UnrejectMappingCandidateUseCase,
)
from src.application.use_cases.user_settings import (
    PatchUserSettingsCommand,
    PatchUserSettingsUseCase,
)
from src.application.workflows.nodes.enricher import make_liked_status_enricher
from src.domain.entities import OperationResult, Track, TrackList
from src.domain.entities.likes import LikedSong
from src.domain.entities.preference import PreferenceState, TrackPreference
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorQuotaExhaustedError,
    EnrichmentFailedError,
)
from src.domain.matching.content_digest import service_side
from src.domain.repositories.resolution import RejectionCandidate
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors._shared import connections
from src.infrastructure.connectors.apple.inward_resolver import AppleMusicInwardResolver
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.database.models import (
    DBTrack,
    DBTrackArtist,
    DBTrackLike,
    DBTrackPreference,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from src.infrastructure.persistence.repositories.resolution import (
    ResolutionNegativeRepository,
)
from tests.fixtures import make_connector_track, make_track
from tests.fixtures.connector_transport import FakeTokenStorage
from tests.fixtures.ratings import rate_by_hand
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


async def _export(
    session: AsyncSession, service: str = "newfm", *, limit: int | None = None
) -> OperationResult:
    return await ExportLikesUseCase().execute(
        ExportLikesCommand(user_id=TEST_USER_ID, connector=service, max_exports=limit),
        get_unit_of_work(session),
    )


async def _star_here(
    session: AsyncSession, *titles: str, with_isrc: bool = True
) -> None:
    """Songs that the user rated Star long ago, and has on no service."""
    uow = get_unit_of_work(session)
    songs = await uow.get_track_repository().save_tracks([
        make_track(
            title=title,
            isrc=isrc_of(title) if with_isrc else None,
            duration_ms=200_000,
            connector_track_identifiers={},
        )
        for title in titles
    ])
    await _star(uow, songs)


async def _star(uow: UnitOfWorkProtocol, songs: Sequence[Track]) -> None:
    await uow.get_preference_repository().set_preferences(
        [
            TrackPreference(TEST_USER_ID, song.id, "star", "manual", LONG_AGO)
            for song in songs
        ],
        user_id=TEST_USER_ID,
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
    await _star_here(db_session, "Older 1", "Older 2")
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
    await _star_here(db_session, "Refused", "Taken")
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
    await _star_here(db_session, *(f"Sent {number}" for number in range(200)))
    await _export(db_session)
    service.asked.clear()
    await _import(db_session)

    assert "The user's own" in await _liked_on(db_session, "newfm")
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

    assert await _liked_on(db_session, "newfm") == {"One", "Two", "Three"}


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
    assert len(await _liked_on(db_session, "newfm")) == 15

    await _import(db_session)
    assert len(await _liked_on(db_session, "newfm")) == 20


async def test_a_forced_import_reads_the_whole_list_again(
    db_session: AsyncSession, new_fm: Install
):
    service = new_fm(page_size=1)
    service.like("Creep", LONG_AGO)
    await _import(db_session)
    # The service lists an old like that it did not list before.
    service.likes.append(LikedSong(make_connector_track("late", "newfm"), LONG_AGO))

    await _import(db_session)
    assert "Song late" not in await _liked_on(db_session, "newfm")
    await _import(db_session, force=True)

    assert "Song late" in await _liked_on(db_session, "newfm")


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

    is_read = "Song old" in await _liked_on(db_session, "newfm")
    assert is_read is (account_id == "second")


async def test_a_like_that_is_here_keeps_its_date(
    db_session: AsyncSession, new_fm: Install
):
    """Otherwise an old like becomes the latest one."""
    service = new_fm()
    service.like("Creep", LONG_AGO)
    await _import(db_session)
    service.likes.clear()
    service.like("Creep", LONG_AGO + timedelta(days=900))

    await _import(db_session, force=True)

    assert await _likes(db_session) == {("Creep", "newfm", LONG_AGO)}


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
        (title, "spotify", liked_at) for title, liked_at in remote.liked.items()
    }

    first = await _import(db_session, "spotify")
    assert await _likes(db_session) == expected
    second = await _import(db_session, "spotify")

    assert await _likes(db_session) == expected
    assert first.summary_metrics.get("imported") == 2
    assert second.summary_metrics.get("imported") == 0


@pytest.fixture
def apple(monkeypatch: pytest.MonkeyPatch, remote: RemoteLikes) -> RemoteLikes:
    """What the user likes on Apple Music, apart from the other services."""
    apple = RemoteLikes()
    registry = discover_connectors()
    config = registry["apple"] | {"factory": partial(SERVICE_LIKES["apple"], apple)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry | {"apple": config})
    return apple


async def test_a_heart_becomes_a_yah_and_a_love_where_the_user_wants_one(
    db_session: AsyncSession, apple: RemoteLikes, remote: RemoteLikes
):
    apple.liked = {"Lucky": LONG_AGO}

    await _import(db_session, "apple")
    await _export(db_session, "lastfm")
    assert await _ratings(db_session) == {"Lucky": "yah"}
    assert remote.liked == {}

    await PatchUserSettingsUseCase().execute(
        PatchUserSettingsCommand(TEST_USER_ID, {"like_means": {"lastfm": "yah"}}),
        get_unit_of_work(db_session),
    )
    for _ in range(2):
        await _import(db_session, "apple")
        await _export(db_session, "lastfm")
        await _export(db_session, "apple")

    assert {(title, place) for title, place, _ in await _likes(db_session)} == {
        ("Lucky", "apple"),
        ("Lucky", "lastfm"),
    }
    assert [*remote.liked] == ["Lucky"]
    assert apple.writes == []


async def test_a_heart_belongs_to_the_song_that_was_played(
    db_session: AsyncSession, apple: RemoteLikes
):
    """The playlist names no ISRC, so without the catalog it would be a second song."""
    connector = SERVICE_LIKES["apple"](apple)
    played, _ = await AppleMusicInwardResolver(
        connector.client
    ).resolve_to_canonical_tracks(
        ["Lucky"], get_unit_of_work(db_session), user_id=TEST_USER_ID
    )
    apple.liked = {"Lucky": LONG_AGO}

    await _import(db_session, "apple")

    songs = await db_session.execute(
        text(
            "SELECT t.id, t.isrc FROM tracks t JOIN track_likes l ON l.track_id = t.id"
        )
    )
    assert set(songs.tuples()) == {(played["Lucky"].id, isrc_of("Lucky"))}


async def test_a_like_from_here_gets_a_heart_unless_the_user_dislikes_the_song(
    db_session: AsyncSession, apple: RemoteLikes
):
    apple.has = frozenset({"Lucky", "Creep"})
    apple.disliked = {"Creep"}
    await _star_here(db_session, "Lucky", "Creep", "Not on Apple Music")

    result = await _export(db_session, "apple")

    assert [*apple.liked] == ["Lucky"]
    assert result.summary_metrics.get("exported") == 1
    assert result.summary_metrics.get("unsendable") == 2
    assert not result.is_failure
    # Dated by the rating.
    assert ("Lucky", "apple", LONG_AGO) in await _likes(db_session)
    assert await _liked_on(db_session, "apple") == {"Lucky"}


async def test_likes_go_to_lastfm_once(db_session: AsyncSession, remote: RemoteLikes):
    await _star_here(db_session, "Lucky", "Creep")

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
    await _star(uow, [nameless])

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


@pytest.mark.parametrize("rated_again", [None, "star"])
async def test_a_like_that_the_user_took_back_on_spotify_never_returns(
    db_session: AsyncSession, remote: RemoteLikes, rated_again: PreferenceState | None
):
    """The song is still a Yah here, and a Star is no wish to like it there again."""
    remote.liked = {"Kept": LONG_AGO, "Taken back": LONG_AGO}
    await _import(db_session, "spotify")
    del remote.liked["Taken back"]

    marked = await _workflow_checks(
        db_session, SERVICE_LIKES["spotify"](remote), "spotify"
    )
    if rated_again:
        await rate_by_hand(db_session, "Taken back", rated_again)
    await _export(db_session, "spotify")

    assert marked == {"Kept": True, "Taken back": False}
    assert remote.writes == []
    assert [*remote.liked] == ["Kept"]


async def _ratings(session: AsyncSession) -> dict[str, str]:
    rows = await session.execute(
        text(
            "SELECT t.title, p.state FROM track_preferences p"
            " JOIN tracks t ON t.id = p.track_id"
        )
    )
    return dict(rows.tuples().all())


async def _library(session: AsyncSession) -> TrackList:
    """Every song that mixd has, as a workflow reads it."""
    ids = (await session.scalars(text("SELECT id FROM tracks ORDER BY title"))).all()
    repo = get_unit_of_work(session).get_track_repository()
    songs = await repo.find_tracks_by_ids(ids)
    return TrackList(tracks=[songs[song] for song in ids])


async def _workflow_checks(
    session: AsyncSession, checker: object, service: str = "newfm"
) -> dict[str, bool]:
    """Run the node that checks likes. Gives what it says about each song."""
    uow = get_unit_of_work(session)
    workflow = MagicMock(user_id=TEST_USER_ID, execute_service=lambda work: work(uow))
    workflow.connectors.describe = discovery.describe_connector
    workflow.connectors.get_connector.return_value = checker
    check = make_liked_status_enricher(discovery.describe_connector(service))
    result = await check(
        {"tracklist": await _library(session), "workflow_context": workflow}, {}
    )
    return {
        song.title: song.is_liked_on(service) for song in result["tracklist"].tracks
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


async def _workflow_looks_up(
    session: AsyncSession, service: FakeLikesService
) -> MatchAndIdentifyTracksResult:
    """What the enrichment of a workflow does for the songs of the library."""
    return await MatchAndIdentifyTracksUseCase().execute(
        MatchAndIdentifyTracksCommand(
            user_id=TEST_USER_ID,
            tracklist=await _library(session),
            connector="newfm",
            connector_instance=service,
        ),
        get_unit_of_work(session),
    )


async def _with_an_id(session: AsyncSession) -> set[str]:
    """The songs whose id at the service is stored."""
    rows = await session.scalars(
        text(
            "SELECT t.title FROM track_mappings m JOIN tracks t ON t.id = m.track_id"
            " WHERE m.connector_name = 'newfm' AND m.superseded_at IS NULL"
        )
    )
    return set(rows)


async def _delete(session: AsyncSession, song: Track) -> None:
    """What happens to the song that loses a merge."""
    for model, column in (
        (DBTrackLike, DBTrackLike.track_id),
        (DBTrackPreference, DBTrackPreference.track_id),
        (DBTrackArtist, DBTrackArtist.track_id),
        (DBTrack, DBTrack.id),
    ):
        await session.execute(delete(model).where(column == song.id))


async def _to_send(session: AsyncSession, service: str = "newfm") -> int:
    to_send, _ = await count_exports(
        [service], get_unit_of_work(session), user_id=TEST_USER_ID
    )
    return to_send[service]


class TestAServiceThatWantsItsOwnId:
    """It takes a like by its id of the song, which the export looks up first."""

    async def test_a_song_that_it_does_not_have_is_not_asked_for_at_each_run(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        service.lacks = frozenset({"Not there"})
        await _star_here(db_session, "Not there", "There")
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
        await _star_here(db_session, "Not there")
        await _workflow_looks_up(db_session, service)
        service.looked_for.clear()

        await _export(db_session)

        assert service.looked_for == []

    async def test_a_song_that_was_found_keeps_its_id(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        service.refuses = frozenset({"Refused"})
        await _star_here(db_session, "Refused")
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
        await _star_here(db_session, "Song")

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
        await _star_here(db_session, "Song")

        with pytest.raises(ConnectorAuthRequiredError, match="Reconnect"):
            await _export(db_session)

        assert service.sent == []
        assert await _liked_on(db_session, "newfm") == set()
        assert await _clocks(db_session) == set()

    @pytest.mark.parametrize("it_has_the_song", [True, False])
    async def test_a_song_deleted_during_the_lookup_costs_only_itself(
        self, db_session: AsyncSession, new_fm: Install, it_has_the_song: bool
    ):
        service = new_fm(by_id=True)
        await _star_here(db_session, "Gone", "Found", "Missing")
        service.lacks = frozenset(
            {"Missing"} if it_has_the_song else {"Missing", "Gone"}
        )

        async def delete_it(song: Track) -> None:
            if song.title == "Gone":
                await _delete(db_session, song)

        service.on_search = delete_it

        result = await _workflow_looks_up(db_session, service)

        assert result.errors == []
        assert await _with_an_id(db_session) == {"Found"}
        assert await _clocks(db_session) == {("Missing", "newfm")}

    async def test_a_like_that_got_there_is_on_record_whatever_the_lookup_did(
        self, db_session: AsyncSession, new_fm: Install
    ):
        """Else the next export would like it again, also when the user took it back."""
        service = new_fm(by_id=True)
        await _star_here(db_session, "Known")
        await _workflow_looks_up(db_session, service)
        await _star_here(db_session, "Gone")
        service.lacks = frozenset({"Gone"})
        service.on_search = partial(_delete, db_session)

        await _export(db_session)
        await _export(db_session)

        assert service.sent == ["Known"]
        assert await _liked_on(db_session, "newfm") == {"Known"}

    async def test_answers_that_cant_be_stored_leave_the_transaction_usable(
        self,
        db_session: AsyncSession,
        new_fm: Install,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """The caller goes on with it, because the lookup only reports the error."""

        async def fail(self: ResolutionNegativeRepository, **_: object) -> int:
            return (await self.session.scalars(text("SELECT 1 / 0"))).one()

        monkeypatch.setattr(ResolutionNegativeRepository, "upsert_not_on_service", fail)
        service = new_fm(by_id=True)
        await _star_here(db_session, "Song")

        result = await _workflow_looks_up(db_session, service)

        assert "division by zero" in result.errors[0]
        assert await _ratings(db_session) == {"Song": "star"}

    async def _until_the_quota_is_gone(
        self, session: AsyncSession, service: FakeLikesService, allowed: int
    ) -> None:
        titles = [f"Song {number:02d}" for number in range(20)]
        service.lacks = frozenset({"Song 03"})
        await _star_here(session, *titles)

        async def count(_: Track) -> None:
            if len(service.looked_for) > allowed:
                raise ConnectorQuotaExhaustedError("newfm", label="New FM")

        service.on_search = count

    async def test_a_quota_that_ends_in_the_middle_keeps_the_answers_so_far(
        self, db_session: AsyncSession, new_fm: Install
    ):
        """Else each run would spend the whole quota on the same songs."""
        service = new_fm(by_id=True)
        await self._until_the_quota_is_gone(db_session, service, 15)

        with pytest.raises(ConnectorQuotaExhaustedError):
            await _workflow_looks_up(db_session, service)

        assert await _with_an_id(db_session) == {
            f"Song {number:02d}" for number in range(15) if number != 3
        }
        assert await _clocks(db_session) == {("Song 03", "newfm")}
        service.on_search = None
        service.looked_for.clear()
        await _workflow_looks_up(db_session, service)
        assert service.looked_for == [f"Song {number:02d}" for number in range(15, 20)]

    async def test_an_export_that_ends_there_keeps_them_too(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        await self._until_the_quota_is_gone(db_session, service, 15)

        with pytest.raises(ConnectorQuotaExhaustedError):
            await _export(db_session)

        answered = set(service.looked_for[:15])
        assert await _with_an_id(db_session) == answered - {"Song 03"}
        assert service.sent == []

    async def test_an_enrichment_that_fails_afterwards_keeps_them_too(
        self, db_session: AsyncSession, new_fm: Install
    ):
        """The same quota is gone for the numbers of the songs."""
        service = new_fm(by_id=True)
        await self._until_the_quota_is_gone(db_session, service, 15)
        numbers = MagicMock()
        numbers.get_connector_metrics.side_effect = ConnectorQuotaExhaustedError(
            "newfm"
        )

        with pytest.raises(EnrichmentFailedError):
            await EnrichTracksUseCase(metric_config=numbers).execute(
                EnrichTracksCommand(
                    user_id=TEST_USER_ID,
                    tracklist=await _library(db_session),
                    enrichment_config=EnrichmentConfig(
                        enrichment_type="external_metadata",
                        connector="newfm",
                        connector_instance=service,
                        track_metric_names=["popularity"],
                    ),
                ),
                get_unit_of_work(db_session),
            )

        assert len(await _with_an_id(db_session)) == 14

    @pytest.mark.parametrize(
        "change",
        [
            {"isrc": "GBAYE0000001"},
            {"title": "Another title"},
            {"artists": {"names": ["Somebody"]}, "artists_text": "Somebody"},
        ],
    )
    async def test_a_song_that_changed_is_asked_for_at_once(
        self, db_session: AsyncSession, new_fm: Install, change: dict[str, object]
    ):
        """The answer was about what mixd knew then."""
        service = new_fm(by_id=True)
        service.lacks = frozenset({"Song"})
        await _star_here(db_session, "Song")
        await _export(db_session)
        assert await _to_send(db_session) == 0
        service.lacks = frozenset()
        service.looked_for.clear()

        await db_session.execute(update(DBTrack).values(**change))
        db_session.expire_all()

        assert await _to_send(db_session) == 1
        await _export(db_session)
        assert len(service.looked_for) == 1
        assert len(service.sent) == 1

    async def test_a_song_that_it_cant_be_asked_about_waits_for_an_isrc(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        await _star_here(db_session, "Song", with_isrc=False)
        assert await _to_send(db_session) == 0

        result = await _export(db_session)

        assert result.summary_metrics.get("unsendable") == 1
        assert service.looked_for == []
        assert await _clocks(db_session) == set()

        await db_session.execute(
            text("UPDATE tracks SET isrc = :isrc"), {"isrc": isrc_of("Song")}
        )
        db_session.expire_all()
        assert await _to_send(db_session) == 1
        await _export(db_session)
        assert service.sent == ["Song"]

    async def test_a_pair_that_the_user_gives_free_is_looked_up_at_once(
        self, db_session: AsyncSession, new_fm: Install
    ):
        """The command says that it is a candidate again."""
        service = new_fm(by_id=True)
        await _star_here(db_session, "Song")
        [song] = (await _library(db_session)).tracks
        uow = get_unit_of_work(db_session)
        recorder = uow.get_resolution_recorder()
        await recorder.remember_rejections(
            [
                RejectionCandidate(
                    connector=service_side("id-Song", {"title": "Song"}),
                    candidate_track=song,
                )
            ],
            user_id=TEST_USER_ID,
            connector_name="newfm",
        )
        await _export(db_session)
        assert service.sent == []
        refused = await recorder.connector_track_ids(
            ["id-Song"], connector_name="newfm"
        )

        await UnrejectMappingCandidateUseCase().execute(
            UnrejectMappingCandidateCommand(
                user_id=TEST_USER_ID,
                connector_track_id=refused["id-Song"],
                candidate_track_id=song.id,
            ),
            uow,
        )
        await _export(db_session)

        assert service.sent == ["Song"]

    async def test_a_small_limit_still_looks_up_a_full_batch(
        self, db_session: AsyncSession, new_fm: Install
    ):
        service = new_fm(by_id=True)
        titles = [f"Song {number}" for number in range(60)]
        service.lacks = frozenset(titles)
        await _star_here(db_session, *titles)

        await _export(db_session, limit=1)

        assert service.lookups == [50, 10]

    async def test_a_song_that_was_found_over_the_limit_takes_the_place_of_a_failure(
        self, db_session: AsyncSession, new_fm: Install
    ):
        """It is asked for once, and no like goes over the limit."""
        service = new_fm(by_id=True)
        await _star_here(db_session, "One", "Two", "Three")
        service.refuses_next = 1

        await _export(db_session, limit=1)

        assert len(service.sent) == 2
        assert len(await _liked_on(db_session, "newfm")) == 1
        assert service.lookups == [3]

    async def test_a_lookup_that_fails_counts_once_whatever_its_size(
        self, db_session: AsyncSession, new_fm: Install
    ):
        """One request asks for many songs. Ten that fail in a row end the export."""
        service = new_fm(by_id=True)
        await _star_here(db_session, *(f"Song {number}" for number in range(550)))
        service.search_error = RuntimeError("New FM is down")

        result = await _export(db_session)

        assert service.lookups == [50] * 10
        assert result.summary_metrics.get("errors") == 500


async def test_a_search_that_missed_holds_back_no_like_that_goes_by_name(
    db_session: AsyncSession, new_fm: Install
):
    """Else a daily workflow would renew the clock, and the like would never go."""
    service = new_fm()
    service.lacks = frozenset({"Song"})
    await _star_here(db_session, "Song")
    await _workflow_looks_up(db_session, service)
    assert await _clocks(db_session) == {("Song", "newfm")}
    assert await _to_send(db_session) == 1

    await _export(db_session)

    assert service.sent == ["Song"]
