"""A like rates its song, and a rating by hand sends the like or takes it back.

Taking a like back deletes it at the service, so most cases here say when mixd leaves
it alone. "New FM" stands in for a service that lists, takes and checks likes, and
dates them. ``test_likes_both_ways.py`` has the import and the export themselves.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.use_cases.export_likes import (
    ExportLikesCommand,
    ExportLikesUseCase,
    count_exports,
)
from src.application.use_cases.import_likes import (
    ImportLikesCommand,
    ImportLikesUseCase,
)
from src.application.use_cases.user_settings import (
    PatchUserSettingsCommand,
    PatchUserSettingsUseCase,
)
from src.application.workflows.nodes.enricher import make_liked_status_enricher
from src.domain.entities import OperationResult, TrackList
from src.domain.entities.preference import (
    LikeMeans,
    PreferenceState,
    plan_preference_changes,
)
from src.domain.entities.sourced_metadata import MetadataSource
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from src.infrastructure.persistence.repositories.track.preferences import (
    TrackPreferenceRepository,
)
from tests.fixtures.ratings import rate_by_hand
from tests.fixtures.service_likes import FakeLikesService, fake_likes_config
from tests.fixtures.tenants import TEST_USER_ID

LONG_AGO = datetime(2019, 5, 1, 12, tzinfo=UTC)
LAST_YEAR = LONG_AGO + timedelta(days=2000)

pytestmark = pytest.mark.usefixtures("signed_in")

type Install = Callable[..., FakeLikesService]


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Install:
    """Adds the service "newfm" to the registry."""

    def add(*, dated: bool = True) -> FakeLikesService:
        service = FakeLikesService(by_id=True)
        config = fake_likes_config(service, newest_first=dated)
        registry = discover_connectors() | {"newfm": config}
        monkeypatch.setattr(discovery, "_connectors_cache", registry)
        return service

    return add


@pytest.fixture
def service(install: Install) -> FakeLikesService:
    return install()


async def _import(session: AsyncSession) -> OperationResult:
    return await ImportLikesUseCase().execute(
        ImportLikesCommand(user_id=TEST_USER_ID, connector="newfm"),
        get_unit_of_work(session),
    )


async def _export(session: AsyncSession, **options) -> OperationResult:
    return await ExportLikesUseCase().execute(
        ExportLikesCommand(user_id=TEST_USER_ID, connector="newfm", **options),
        get_unit_of_work(session),
    )


async def _to_take_back(session: AsyncSession) -> int:
    _, counts = await count_exports(
        ["newfm"], get_unit_of_work(session), user_id=TEST_USER_ID
    )
    return counts["newfm"]


async def _like_means(session: AsyncSession, means: LikeMeans) -> None:
    await PatchUserSettingsUseCase().execute(
        PatchUserSettingsCommand(TEST_USER_ID, {"like_means": {"newfm": means}}),
        get_unit_of_work(session),
    )


async def _rate_automatically(
    session: AsyncSession,
    title: str,
    state: PreferenceState,
    source: MetadataSource = "playlist_assignment",
) -> None:
    """The song was added to a playlist with a rule, now."""
    uow = get_unit_of_work(session)
    song = await session.scalar(
        text("SELECT id FROM tracks WHERE title = :title"), {"title": title}
    )
    preferences = uow.get_preference_repository()
    existing = await preferences.get_preferences([song], user_id=TEST_USER_ID)
    to_set, events = plan_preference_changes(
        {song: (state, datetime.now(UTC))},
        existing,
        user_id=TEST_USER_ID,
        source=source,
    )
    assert to_set
    await preferences.set_preferences(to_set, user_id=TEST_USER_ID)
    await preferences.add_events(events, user_id=TEST_USER_ID)


async def _check_in_a_workflow(
    session: AsyncSession, service: FakeLikesService
) -> None:
    """A workflow asks which of the songs are liked there. The answer has no dates."""
    uow = get_unit_of_work(session)
    songs = await session.scalars(text("SELECT id FROM tracks"))
    tracks = await uow.get_track_repository().find_tracks_by_ids(list(songs))
    workflow = MagicMock(user_id=TEST_USER_ID, execute_service=lambda work: work(uow))
    workflow.connectors.describe = discovery.describe_connector
    workflow.connectors.get_connector.return_value = service
    await make_liked_status_enricher(discovery.describe_connector("newfm"))(
        {"tracklist": TrackList([*tracks.values()]), "workflow_context": workflow}, {}
    )


async def _rating(session: AsyncSession, title: str) -> tuple | None:
    row = await session.execute(
        text(
            "SELECT p.state, p.source, p.preferred_at FROM track_preferences p"
            " JOIN tracks t ON t.id = p.track_id WHERE t.title = :title"
        ),
        {"title": title},
    )
    found = row.one_or_none()
    return tuple(found) if found else None


async def _on_record(session: AsyncSession) -> set[str]:
    rows = await session.scalars(
        text(
            "SELECT t.title FROM track_likes l JOIN tracks t ON t.id = l.track_id"
            " WHERE l.service = 'newfm' AND l.taken_back_at IS NULL"
        )
    )
    return set(rows)


def _there(service: FakeLikesService) -> set[str]:
    return {like.song.title for like in service.likes}


@pytest.fixture
async def liked(db_session: AsyncSession, service: FakeLikesService) -> None:
    """One song, liked on New FM long ago and imported, so it is a Yah."""
    service.like("Song", LONG_AGO)
    await _import(db_session)


class TestANewLikeRatesItsSong:
    async def test_it_is_a_yah_since_the_like(
        self, db_session: AsyncSession, liked: None
    ):
        assert await _rating(db_session, "Song") == ("yah", "service_import", LONG_AGO)
        events = await db_session.execute(
            text(
                "SELECT old_state, new_state, source, preferred_at"
                " FROM track_preference_events"
            )
        )
        assert [tuple(e) for e in events] == [(None, "yah", "service_import", LONG_AGO)]
        places = await db_session.scalars(text("SELECT service FROM track_likes"))
        assert places.all() == ["newfm"]

    @pytest.mark.parametrize(
        ("before", "after"),
        [("hmm", "yah"), ("nah", "yah"), ("skip", "yah"), ("star", "star")],
    )
    async def test_a_like_after_the_rating_raises_it(
        self,
        db_session: AsyncSession,
        service: FakeLikesService,
        before: PreferenceState,
        after: str,
    ):
        service.like("Song", LONG_AGO)
        await _import(db_session)
        await rate_by_hand(db_session, "Song", before, at=LAST_YEAR)
        await _export(db_session)
        # The like of a lowered song is gone now, there and here. This is a new one.
        service.likes.clear()
        await db_session.execute(text("DELETE FROM track_likes"))
        service.like("Song", LAST_YEAR + timedelta(days=1))

        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[0] == after
        assert await _to_take_back(db_session) == 0

    @pytest.mark.parametrize("state", ["nah", "skip"])
    async def test_a_song_turned_down_after_the_like_loses_the_like(
        self,
        db_session: AsyncSession,
        service: FakeLikesService,
        state: PreferenceState,
    ):
        """The user rated it here before mixd had seen the like."""
        service.like("Song", LAST_YEAR)
        await _import(db_session)
        await rate_by_hand(db_session, "Song", state)
        await db_session.execute(text("DELETE FROM track_likes"))

        await _import(db_session)
        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[:2] == (state, "manual")
        assert await _to_take_back(db_session) == 1
        await _export(db_session)
        assert _there(service) == set()

    async def test_a_second_import_of_the_same_like_changes_nothing(
        self, db_session: AsyncSession, liked: None
    ):
        await rate_by_hand(db_session, "Song", "nah")

        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[0] == "nah"

    async def test_a_like_found_by_a_workflow_rates_its_song_too(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await db_session.execute(text("DELETE FROM track_likes"))
        await db_session.execute(text("DELETE FROM track_preferences"))

        await _check_in_a_workflow(db_session, service)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[:2] == ("yah", "service_import")


class TestAWorkflowFindsALikeBeforeTheImport:
    """The workflow can't date the like, and the import can."""

    @pytest.fixture
    async def found(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ) -> None:
        """Mixd knows the song, which is a Nah since last year, and not its like."""
        # The import that rated the song ran before the Nah.
        await db_session.execute(
            text("UPDATE track_preference_events SET created_at = :at"),
            {"at": LONG_AGO},
        )
        await rate_by_hand(db_session, "Song", "nah", at=LAST_YEAR)
        await db_session.execute(text("DELETE FROM track_likes"))
        await db_session.execute(text("UPDATE sync_checkpoints SET cursor = NULL"))
        await _check_in_a_workflow(db_session, service)
        assert await _on_record(db_session) == {"Song"}
        assert await _to_take_back(db_session) == 0

    async def test_one_from_before_the_nah_goes(
        self, db_session: AsyncSession, found: None, service: FakeLikesService
    ):
        await _import(db_session)
        assert await _to_take_back(db_session) == 1
        await _export(db_session)

        assert _there(service) == set()

    async def test_one_from_after_the_nah_raises_the_rating(
        self, db_session: AsyncSession, found: None, service: FakeLikesService
    ):
        service.likes.clear()
        since = LAST_YEAR + timedelta(days=1)
        service.like("Song", since)

        await _import(db_session)

        assert await _rating(db_session, "Song") == ("yah", "service_import", since)
        assert await _to_take_back(db_session) == 0

    async def test_one_whose_song_is_no_nah_any_more_stays(
        self, db_session: AsyncSession, found: None, service: FakeLikesService
    ):
        await rate_by_hand(db_session, "Song", "skip")
        await rate_by_hand(db_session, "Song", "yah")

        await _import(db_session)
        await _export(db_session)

        assert _there(service) == {"Song"}

    @pytest.mark.parametrize("state", ["hmm", None])
    async def test_one_whose_song_was_rated_anew_changes_no_rating(
        self,
        db_session: AsyncSession,
        found: None,
        service: FakeLikesService,
        state: PreferenceState | None,
    ):
        """The user rated it after mixd knew the like. Only the date is news."""
        await rate_by_hand(db_session, "Song", state)
        before = await _rating(db_session, "Song")

        await _import(db_session)

        assert await _rating(db_session, "Song") == before
        assert await _to_take_back(db_session) == 0

    async def test_a_merge_takes_the_date_of_the_other_like(
        self, db_session: AsyncSession, found: None, service: FakeLikesService
    ):
        """The user left that one alone."""
        service.like("Other", LONG_AGO)
        await _import(db_session)
        await db_session.execute(
            text(
                "UPDATE track_likes SET liked_at = NULL, removal_asked_at = NULL"
                " WHERE track_id = (SELECT id FROM tracks WHERE title = 'Song')"
            )
        )
        rows = await db_session.execute(text("SELECT title, id FROM tracks"))
        ids = dict(rows.tuples().all())
        await (
            get_unit_of_work(db_session)
            .get_track_repository()
            .move_references_to_track(ids["Other"], ids["Song"])
        )

        [liked_at] = await db_session.scalars(text("SELECT liked_at FROM track_likes"))
        assert liked_at == LONG_AGO


class TestALikeWithoutADate:
    """Nobody can say if it was set before the song was turned down, or after."""

    @pytest.fixture
    def service(self, install: Install) -> FakeLikesService:
        return install(dated=False)

    async def test_both_stay_as_they_are(
        self, db_session: AsyncSession, service: FakeLikesService
    ):
        service.like("Song", None)
        await _import(db_session)
        await rate_by_hand(db_session, "Song", "nah")
        await db_session.execute(text("DELETE FROM track_likes"))
        await db_session.execute(text("UPDATE sync_checkpoints SET cursor = NULL"))

        await _import(db_session)
        await _export(db_session)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[0] == "nah"
        assert _there(service) == {"Song"}

    async def test_one_that_an_earlier_import_did_not_see_is_newer(
        self, db_session: AsyncSession, service: FakeLikesService
    ):
        service.like("Other", None)
        service.like("Song", None)
        await _import(db_session)
        await rate_by_hand(db_session, "Song", "nah", at=LAST_YEAR)
        await db_session.execute(text("DELETE FROM track_likes"))

        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[0] == "yah"


class TestALowerRatingByHandTakesTheLikeBack:
    @pytest.mark.parametrize("state", ["hmm", "skip", "nah", None])
    async def test_the_next_export_removes_it_there_and_here(
        self,
        db_session: AsyncSession,
        liked: None,
        service: FakeLikesService,
        state: PreferenceState | None,
    ):
        service.like("Other", LONG_AGO)
        await _import(db_session)

        await rate_by_hand(db_session, "Song", state)
        assert _there(service) == {"Song", "Other"}
        assert await _to_take_back(db_session) == 1
        result = await _export(db_session)

        assert _there(service) == {"Other"}
        assert await _on_record(db_session) == {"Other"}
        assert result.summary_metrics.get("taken_back") == 1
        assert service.sent == []
        assert await _to_take_back(db_session) == 0

    async def test_it_goes_from_every_id_of_the_song(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await db_session.execute(
            text(
                "WITH twin AS (INSERT INTO connector_tracks (id, connector_name,"
                " connector_track_identifier, title, artists, raw_metadata,"
                " last_updated, created_at, updated_at)"
                " SELECT gen_random_uuid(), connector_name, 'id-twin', title, artists,"
                " raw_metadata, now(), now(), now() FROM connector_tracks"
                " RETURNING id)"
                " INSERT INTO track_mappings (id, user_id, track_id,"
                " connector_track_id, connector_name, match_method, confidence,"
                " origin, is_primary, created_at, updated_at)"
                " SELECT gen_random_uuid(), user_id, track_id, twin.id, connector_name,"
                " match_method, confidence, origin, false, now(), now()"
                " FROM track_mappings, twin"
            )
        )
        await rate_by_hand(db_session, "Song", "nah")

        await _export(db_session)

        assert sorted(service.removed) == ["id-Song", "id-twin"]

    async def test_a_star_that_becomes_a_yah_counts_where_only_stars_are_liked(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await rate_by_hand(db_session, "Song", "star")
        await _export(db_session)
        await rate_by_hand(db_session, "Song", "yah")
        assert await _to_take_back(db_session) == 0

        await rate_by_hand(db_session, "Song", "star")
        await _like_means(db_session, "star")
        await rate_by_hand(db_session, "Song", "yah")
        await _export(db_session)

        assert _there(service) == set()

    @pytest.mark.parametrize(
        "steps",
        [
            ("nah", "hmm"),
            ("skip", None),
            ("nah", "skip", "hmm"),
            ("hmm", "nah", "hmm"),
            (None, "skip", "hmm"),
        ],
    )
    async def test_the_steps_on_the_way_down_dont_count(
        self,
        db_session: AsyncSession,
        liked: None,
        service: FakeLikesService,
        steps: tuple[PreferenceState | None, ...],
    ):
        """From Yah straight to the last one takes the like back too."""
        for state in steps:
            await rate_by_hand(db_session, "Song", state)

        await _export(db_session)

        assert _there(service) == set()

    async def test_a_star_that_ends_as_a_yah_by_way_of_a_nah_counts_too(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await _like_means(db_session, "star")
        for state in ("star", "nah", "yah"):
            await rate_by_hand(db_session, "Song", state)

        await _export(db_session)

        assert _there(service) == set()

    async def test_a_failure_keeps_the_like_for_the_next_export(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await rate_by_hand(db_session, "Song", "nah")
        service.refuses = frozenset({"Song"})

        failed = await _export(db_session)

        assert failed.failure_message == (
            "1 of 1 likes could not be taken back (e.g. refused)"
        )
        assert await _on_record(db_session) == {"Song"}
        assert await _to_take_back(db_session) == 1

        service.refuses = frozenset()
        await _export(db_session)
        assert _there(service) == set()


class TestALikeStays:
    """Everything here would delete a like against the user's will."""

    async def _nothing_goes(
        self, session: AsyncSession, service: FakeLikesService
    ) -> None:
        assert await _to_take_back(session) == 0
        await _export(session)
        assert service.removed == []
        assert _there(service) == {"Song"}

    @pytest.mark.parametrize("again", ["yah", "star"])
    async def test_when_the_user_changes_their_mind_before_the_export(
        self,
        db_session: AsyncSession,
        liked: None,
        service: FakeLikesService,
        again: PreferenceState,
    ):
        await rate_by_hand(db_session, "Song", "nah")
        await rate_by_hand(db_session, "Song", again)

        await self._nothing_goes(db_session, service)
        assert service.sent == []

    async def test_when_a_setting_changes(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await _like_means(db_session, "star")

        await self._nothing_goes(db_session, service)

    async def test_when_a_setting_changes_after_a_change_of_mind(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        """The Yah ended the request, so a later setting must not find it again."""
        await rate_by_hand(db_session, "Song", "nah")
        await rate_by_hand(db_session, "Song", "yah")

        await _like_means(db_session, "star")

        await self._nothing_goes(db_session, service)

    async def test_when_a_setting_goes_there_and_back(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        """Under the first change the Yah was enough, so the request ended."""
        await _like_means(db_session, "star")
        await rate_by_hand(db_session, "Song", "star")
        await rate_by_hand(db_session, "Song", "yah")
        assert await _to_take_back(db_session) == 1

        await _like_means(db_session, "yah")
        await _like_means(db_session, "star")

        await self._nothing_goes(db_session, service)

    async def test_when_the_rating_was_too_low_already(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        """The user left the like alone at the first change, and only that one asks."""
        await _like_means(db_session, "star")
        await rate_by_hand(db_session, "Song", "hmm")

        await self._nothing_goes(db_session, service)

    @pytest.mark.parametrize(
        "steps",
        [("nah", "yah"), ("nah", "hmm"), ("nah", "skip", "hmm"), ("hmm", "nah", "hmm")],
    )
    async def test_when_the_song_was_rated_too_low_before_it_was_turned_down(
        self,
        db_session: AsyncSession,
        liked: None,
        service: FakeLikesService,
        steps: tuple[PreferenceState, ...],
    ):
        """From Yah straight to the last one leaves the old love alone too."""
        await _like_means(db_session, "star")
        for state in steps:
            await rate_by_hand(db_session, "Song", state)

        await self._nothing_goes(db_session, service)

    async def test_when_a_playlist_ended_the_request_before_the_steps(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        """The Yah of the playlist is what was there before the second Nah."""
        await _like_means(db_session, "star")
        await rate_by_hand(db_session, "Song", "star")
        await rate_by_hand(db_session, "Song", "nah")
        await _rate_automatically(db_session, "Song", "yah")
        await rate_by_hand(db_session, "Song", "nah")
        await rate_by_hand(db_session, "Song", "hmm")

        await self._nothing_goes(db_session, service)

    async def test_when_it_stood_beside_a_nah_before_mixd_took_likes_back(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        """Every like had a date then, also if a workflow had found it."""
        await rate_by_hand(db_session, "Song", "nah", at=LAST_YEAR)
        await db_session.execute(
            text("UPDATE track_likes SET removal_asked_at = NULL, liked_at = now()")
        )
        await db_session.execute(text("UPDATE sync_checkpoints SET cursor = '150'"))

        await _import(db_session)

        await self._nothing_goes(db_session, service)

    async def test_when_a_playlist_rated_the_song_since(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await rate_by_hand(db_session, "Song", "nah")
        await _rate_automatically(db_session, "Song", "star")

        await self._nothing_goes(db_session, service)

    async def test_when_the_user_liked_it_there_again(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        turned_down_at = datetime.now(UTC)
        await rate_by_hand(db_session, "Song", "nah", at=turned_down_at)
        assert await _to_take_back(db_session) == 1
        service.likes.clear()
        service.like("Song", turned_down_at + timedelta(seconds=1))

        # The export comes before the import that reads the new like.
        await _export(db_session)
        assert _there(service) == {"Song"}
        await _import(db_session)

        assert await _rating(db_session, "Song") == (
            "yah",
            "service_import",
            turned_down_at + timedelta(seconds=1),
        )
        await self._nothing_goes(db_session, service)

    async def test_when_the_service_cant_say_what_is_liked_now(
        self,
        db_session: AsyncSession,
        liked: None,
        service: FakeLikesService,
        monkeypatch: pytest.MonkeyPatch,
    ):
        async def down(cursor: str | None = None) -> None:
            raise ConnectionError("New FM is down")

        await rate_by_hand(db_session, "Song", "nah")
        monkeypatch.setattr(service, "get_likes", down)

        result = await _export(db_session)

        assert service.removed == []
        assert "New FM is down" in (result.failure_message or "")
        assert await _to_take_back(db_session) == 1


class TestTheUserActsWhileTheExportRuns:
    async def test_a_song_that_is_wanted_again_is_liked_again(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await rate_by_hand(db_session, "Song", "nah")
        service.on_remove = lambda: rate_by_hand(db_session, "Song", "star")

        await _export(db_session)

        assert service.removed == ["id-Song"]
        assert _there(service) == {"Song"}
        assert await _on_record(db_session) == {"Song"}

    async def test_a_song_that_is_wanted_again_before_its_batch_keeps_its_like(
        self, db_session: AsyncSession, service: FakeLikesService
    ):
        titles = {f"Song {n}" for n in range(60)}
        for title in titles:
            service.like(title, LONG_AGO)
        await _import(db_session)
        for title in titles:
            await rate_by_hand(db_session, title, "nah")

        async def want_all_again() -> None:
            service.on_remove = None
            for title in titles:
                await rate_by_hand(db_session, title, "yah")

        service.on_remove = want_all_again

        await _export(db_session)

        assert len(service.removed) == 50
        assert _there(service) == titles

    @pytest.mark.parametrize("state", ["nah", None])
    async def test_a_song_turned_down_while_its_like_is_sent_loses_it_next_time(
        self,
        db_session: AsyncSession,
        liked: None,
        service: FakeLikesService,
        state: PreferenceState | None,
    ):
        await rate_by_hand(db_session, "Song", "nah")
        await _export(db_session)
        await rate_by_hand(db_session, "Song", "yah")
        service.on_send = lambda: rate_by_hand(db_session, "Song", state)

        await _export(db_session)
        assert _there(service) == {"Song"}
        service.on_send = None
        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert (rating and rating[0]) == state
        await _export(db_session)
        assert _there(service) == set()

    async def test_the_steps_dont_count_for_a_like_on_its_way_either(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await db_session.execute(text("DELETE FROM track_likes"))
        service.on_send = lambda: rate_by_hand(db_session, "Song", "nah")
        await _export(db_session)
        service.on_send = None

        await rate_by_hand(db_session, "Song", "hmm")
        await _export(db_session)

        assert _there(service) == set()

    async def test_a_song_turned_down_before_its_batch_is_not_sent(
        self,
        db_session: AsyncSession,
        service: FakeLikesService,
    ):
        titles = [f"Song {n}" for n in range(60)]
        for title in titles:
            service.like(title, LONG_AGO)
        await _import(db_session)
        service.likes.clear()
        await db_session.execute(text("DELETE FROM track_likes"))

        async def turn_all_down() -> None:
            service.on_send = None
            for title in titles:
                await rate_by_hand(db_session, title, "nah")

        service.on_send = turn_all_down

        await _export(db_session)

        assert len(service.sent) == 50


class TestALikeThatMixdTookBack:
    """The service can list it a while longer, and an import can have read it before."""

    @pytest.fixture
    async def taken_back(
        self, db_session: AsyncSession, install: Install, dated: bool, state: str | None
    ) -> FakeLikesService:
        """Liked, turned down, seen by one more import, and taken back."""
        service = install(dated=dated)
        for title in ("Other", "Song"):
            service.like(title, LONG_AGO if dated else None)
        await _import(db_session)
        # The first import was an hour ago, and the rating came after it.
        await db_session.execute(
            text(
                "UPDATE track_preference_events"
                " SET created_at = created_at - interval '1 hour'"
            )
        )
        await rate_by_hand(
            db_session, "Song", state, at=datetime.now(UTC) - timedelta(minutes=5)
        )
        await _import(db_session)
        await _export(db_session)
        assert _there(service) == {"Other"}
        return service

    @pytest.mark.parametrize("dated", [True, False])
    @pytest.mark.parametrize("state", ["nah", "skip", "hmm", None])
    async def test_an_import_that_still_sees_it_changes_nothing(
        self,
        db_session: AsyncSession,
        taken_back: FakeLikesService,
        dated: bool,
        state: str | None,
    ):
        taken_back.like("Song", LONG_AGO if dated else None)

        await _import(db_session)
        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert (rating and rating[0]) == state
        assert await _on_record(db_session) == {"Other"}

    @pytest.mark.parametrize("dated", [False])
    @pytest.mark.parametrize("state", ["nah"])
    async def test_an_import_that_saw_it_is_no_proof_that_it_was_gone(
        self, db_session: AsyncSession, taken_back: FakeLikesService
    ):
        # mixd took it back an hour ago, and the last import was before that.
        await db_session.execute(
            text(
                "UPDATE track_likes SET taken_back_at = now() - interval '1 hour'"
                " WHERE taken_back_at IS NOT NULL"
            )
        )
        before = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        await db_session.execute(
            text("UPDATE sync_checkpoints SET cursor = :mark WHERE cursor <> ''"),
            {"mark": f"{before}|thom"},
        )
        taken_back.like("Song", None)

        await _import(db_session)
        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[0] == "nah"

    @pytest.mark.parametrize("dated", [True, False])
    @pytest.mark.parametrize("state", ["nah"])
    async def test_a_like_that_the_user_sets_again_is_new(
        self, db_session: AsyncSession, taken_back: FakeLikesService, dated: bool
    ):
        # An hour passes, in which an import reads the list without the song.
        await db_session.execute(
            text(
                "UPDATE track_likes SET taken_back_at = now() - interval '1 hour'"
                " WHERE taken_back_at IS NOT NULL"
            )
        )
        await _import(db_session)
        taken_back.like("Song", datetime.now(UTC) if dated else None)

        await _import(db_session)

        rating = await _rating(db_session, "Song")
        assert rating is not None
        assert rating[:2] == ("yah", "service_import")
        assert await _on_record(db_session) == {"Other", "Song"}
        assert await _to_take_back(db_session) == 0

    @pytest.mark.parametrize("dated", [True])
    @pytest.mark.parametrize("state", ["nah"])
    async def test_a_yah_by_hand_sends_it_again(
        self, db_session: AsyncSession, taken_back: FakeLikesService
    ):
        await rate_by_hand(db_session, "Song", "yah")
        await _export(db_session)

        assert _there(taken_back) == {"Other", "Song"}
        assert await _on_record(db_session) == {"Other", "Song"}


class TestWhatALikeMeans:
    async def test_a_new_like_gives_the_rating_that_the_user_chose(
        self, db_session: AsyncSession, service: FakeLikesService
    ):
        await _like_means(db_session, "star")
        service.like("Song", LONG_AGO)

        await _import(db_session)

        assert await _rating(db_session, "Song") == ("star", "service_import", LONG_AGO)

    async def test_another_meaning_changes_no_rating(
        self, db_session: AsyncSession, liked: None
    ):
        await _like_means(db_session, "star")
        await _import(db_session)

        assert await _rating(db_session, "Song") == ("yah", "service_import", LONG_AGO)

    @pytest.mark.parametrize("state", ["nah", "skip"])
    async def test_a_yah_that_is_turned_down_loses_an_old_love_too(
        self,
        db_session: AsyncSession,
        liked: None,
        service: FakeLikesService,
        state: PreferenceState,
    ):
        """A like means Star there, and the song was only a Yah."""
        await _like_means(db_session, "star")

        await rate_by_hand(db_session, "Song", state)
        await _export(db_session)

        assert _there(service) == set()

    async def test_a_yah_that_is_turned_down_by_mistake_keeps_it(
        self, db_session: AsyncSession, liked: None, service: FakeLikesService
    ):
        await _like_means(db_session, "star")

        await rate_by_hand(db_session, "Song", "nah")
        await rate_by_hand(db_session, "Song", "yah")
        await _export(db_session)

        assert _there(service) == {"Song"}


@pytest.mark.parametrize("state", ["nah", "hmm"])
async def test_a_first_rating_by_hand_during_an_import_wins(
    db_session: AsyncSession,
    service: FakeLikesService,
    monkeypatch: pytest.MonkeyPatch,
    state: PreferenceState,
):
    """No lock holds a rating that isn't there yet."""
    service.like("Song", LONG_AGO)
    look = TrackPreferenceRepository.get_preferences
    looks: list[object] = []

    async def then_the_user_rates(repo, *args, **options):
        looks.append(None)
        found = await look(repo, *args, **options)
        if len(looks) == 1:
            await rate_by_hand(db_session, "Song", state)
        return found

    monkeypatch.setattr(
        TrackPreferenceRepository, "get_preferences", then_the_user_rates
    )

    await _import(db_session)

    rating = await _rating(db_session, "Song")
    assert rating is not None
    assert rating[:2] == (state, "manual")
    events = await db_session.scalars(
        text("SELECT source FROM track_preference_events")
    )
    assert events.all() == ["manual"]


class TestAMerge:
    @pytest.mark.parametrize("both_turned_down", [False, True])
    async def test_two_likes_go_only_if_the_user_asked_that_of_both(
        self,
        db_session: AsyncSession,
        service: FakeLikesService,
        both_turned_down: bool,
    ):
        service.like("One", LONG_AGO)
        service.like("Two", LONG_AGO)
        await _import(db_session)
        await rate_by_hand(db_session, "One", "nah")
        if both_turned_down:
            await rate_by_hand(db_session, "Two", "nah")
        rows = await db_session.execute(text("SELECT title, id FROM tracks"))
        ids = dict(rows.tuples().all())

        await (
            get_unit_of_work(db_session)
            .get_track_repository()
            .move_references_to_track(ids["Two"], ids["One"])
        )
        await _export(db_session)

        rating = await _rating(db_session, "One")
        assert rating is not None
        assert rating[0] == "nah"
        assert ("One" in _there(service)) is not both_turned_down

    @pytest.mark.parametrize("before_two", ["star", "yah"])
    async def test_the_steps_count_for_both_songs(
        self, db_session: AsyncSession, service: FakeLikesService, before_two: str
    ):
        """One was a Star. If Two was too low for a like, its old love can be meant."""
        service.like("One", LONG_AGO)
        service.like("Two", LONG_AGO)
        await _import(db_session)
        await _like_means(db_session, "star")
        for title, before in (("One", "star"), ("Two", before_two)):
            await rate_by_hand(db_session, title, before)
            await rate_by_hand(db_session, title, "nah")
        rows = await db_session.execute(text("SELECT title, id FROM tracks"))
        ids = dict(rows.tuples().all())
        await (
            get_unit_of_work(db_session)
            .get_track_repository()
            .move_references_to_track(ids["Two"], ids["One"])
        )

        await rate_by_hand(db_session, "One", "hmm")
        await _export(db_session)

        assert ("One" in _there(service)) is (before_two == "yah")

    @pytest.mark.parametrize("into", ["One", "Two"])
    async def test_a_mark_that_rests_under_a_yah_is_gone(
        self, db_session: AsyncSession, service: FakeLikesService, into: str
    ):
        """Else a later setting would wake it."""
        ids = await self._one_is_turned_down_and_two_is_a_yah(db_session, service)
        [other] = ids.keys() - {into}

        await (
            get_unit_of_work(db_session)
            .get_track_repository()
            .move_references_to_track(ids[other], ids[into])
        )
        await _like_means(db_session, "star")
        await _export(db_session)

        rating = await _rating(db_session, into)
        assert rating is not None
        assert rating[0] == "yah"
        assert service.removed == []

    async def _one_is_turned_down_and_two_is_a_yah(
        self, session: AsyncSession, service: FakeLikesService
    ) -> dict[str, UUID]:
        service.like("Two", LONG_AGO)
        service.like("One", LONG_AGO)
        await _import(session)
        del service.likes[:]
        service.like("One", LONG_AGO)
        rows = await session.execute(text("SELECT title, id FROM tracks"))
        ids = dict(rows.tuples().all())
        await session.execute(
            text("DELETE FROM track_likes WHERE track_id = :two"), {"two": ids["Two"]}
        )
        await rate_by_hand(session, "Two", "star")
        await rate_by_hand(session, "Two", "yah")
        await rate_by_hand(session, "One", "nah")
        return ids

    @pytest.mark.parametrize("into", ["Gone", "There"])
    async def test_a_like_that_is_there_outlives_one_that_was_taken_back(
        self, db_session: AsyncSession, service: FakeLikesService, into: str
    ):
        service.like("Gone", LONG_AGO)
        service.like("There", LAST_YEAR)
        await _import(db_session)
        await rate_by_hand(db_session, "Gone", "nah")
        await _export(db_session)
        rows = await db_session.execute(text("SELECT title, id FROM tracks"))
        ids = dict(rows.tuples().all())
        [other] = ids.keys() - {into}

        await (
            get_unit_of_work(db_session)
            .get_track_repository()
            .move_references_to_track(ids[other], ids[into])
        )
        await _export(db_session)

        likes = await db_session.execute(
            text("SELECT liked_at, removal_asked_at, taken_back_at FROM track_likes")
        )
        assert [tuple(like) for like in likes] == [(LAST_YEAR, None, None)]
        assert _there(service) == {"There"}


async def test_an_export_of_none_only_takes_back(
    db_session: AsyncSession, liked: None, service: FakeLikesService
):
    """A 0 is a limit, and not the lack of one."""
    service.like("Wanted", LONG_AGO)
    await _import(db_session)
    await db_session.execute(
        text(
            "DELETE FROM track_likes WHERE track_id ="
            " (SELECT id FROM tracks WHERE title = 'Wanted')"
        )
    )
    await rate_by_hand(db_session, "Song", "nah")

    result = await _export(db_session, max_exports=0)

    assert service.sent == []
    assert service.removed == ["id-Song"]
    assert result.summary_metrics.get("exported") == 0
    assert result.summary_metrics.get("taken_back") == 1
    assert result.summary_metrics.get("waiting") == 1
    assert not result.is_failure
