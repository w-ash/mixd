"""Playlist rules, from the sync down to the ratings and tags that they give.

"newfm" has the playlists p1, p2 and p3. Each test says which songs they hold. The
service gives no dates, as Apple Music, unless a test sets ``dates``.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import count
from operator import itemgetter
from typing import Any
from uuid import UUID

from attrs import evolve
import pytest

from src.application.runner import execute_use_case
from src.application.services.connector_playlist_sync_service import (
    forget_playlist_access,
)
from src.application.use_cases.apply_playlist_assignments import (
    ApplyPlaylistAssignmentsCommand,
    ApplyPlaylistAssignmentsUseCase,
    run_apply_playlist_assignments,
)
from src.application.use_cases.create_playlist_assignments import (
    CreatePlaylistAssignmentsCommand,
    CreatePlaylistAssignmentsResult,
    CreatePlaylistAssignmentsUseCase,
)
from src.application.use_cases.export_likes import count_exports
from src.application.use_cases.preview_playlist_assignments import (
    PreviewPlaylistAssignmentsCommand,
    PreviewPlaylistAssignmentsResult,
    PreviewPlaylistAssignmentsUseCase,
)
from src.application.use_cases.restore_playlist_assignment import (
    RestorePlaylistAssignmentCommand,
    RestorePlaylistAssignmentUseCase,
)
from src.application.use_cases.set_track_preferences import (
    PreferenceChange,
    SetTrackPreferencesCommand,
    SetTrackPreferencesUseCase,
)
from src.domain.entities.playlist import ConnectorPlaylistItem
from src.domain.entities.playlist_assignment import (
    AssignmentActionType,
    PlaylistRuleSummary,
    ReplacedRatings,
)
from src.domain.entities.preference import PreferenceState, TrackPreference
from src.domain.exceptions import (
    PlaylistAccessRefusedError,
    ServiceUnavailableError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.repositories.track.preferences import (
    TrackPreferenceRepository,
)
from tests.fixtures.db_seeds import commit_playlist_rule
from tests.fixtures.service_playlists import (
    FakePlaylistService,
    RemotePlaylists,
    fake_playlists_config,
)
from tests.fixtures.tenants import TEST_USER_ID

pytestmark = pytest.mark.usefixtures("empty_database")


def _register[S: FakePlaylistService](monkeypatch: pytest.MonkeyPatch, service: S) -> S:
    """Adds the service "newfm" to the registry."""
    registry = discover_connectors() | {"newfm": fake_playlists_config(service)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    return service


@pytest.fixture
def new_fm(monkeypatch: pytest.MonkeyPatch) -> FakePlaylistService:
    return _register(
        monkeypatch,
        FakePlaylistService(RemotePlaylists({"p1": [], "p2": [], "p3": []})),
    )


async def _in_uow[T](work: Callable[[UnitOfWorkProtocol], Awaitable[T]]) -> T:
    async def run(uow: UnitOfWorkProtocol) -> T:
        async with uow:
            result = await work(uow)
            await uow.commit()
            return result

    return await execute_use_case(run, user_id=TEST_USER_ID)


async def _cached(service: FakePlaylistService, playlist: str) -> UUID:
    """The playlist as the user's account has shown it."""

    async def cache(uow: UnitOfWorkProtocol) -> UUID:
        [listed] = [
            p
            for p in await service.fetch_user_playlists()
            if p.connector_playlist_identifier == playlist
        ]
        stored = await uow.get_connector_playlist_repository().upsert_model(
            listed, user_id=TEST_USER_ID
        )
        return stored.id

    return await _in_uow(cache)


async def _rule(
    service: FakePlaylistService,
    playlist: str,
    action_type: AssignmentActionType,
    value: str,
) -> UUID:
    return await commit_playlist_rule(
        TEST_USER_ID, await _cached(service, playlist), action_type, value
    )


async def _run():
    return await run_apply_playlist_assignments(user_id=TEST_USER_ID, service="newfm")


async def _song(identifier: str) -> UUID:
    async def find(uow: UnitOfWorkProtocol) -> UUID:
        found = await uow.get_connector_repository().find_tracks_by_connectors(
            [("newfm", identifier)], user_id=TEST_USER_ID
        )
        return found["newfm", identifier].id

    return await _in_uow(find)


async def _stored_rating(identifier: str) -> TrackPreference | None:
    song = await _song(identifier)

    async def read(uow: UnitOfWorkProtocol) -> TrackPreference | None:
        found = await uow.get_preference_repository().get_preferences(
            [song], user_id=TEST_USER_ID
        )
        return found.get(song)

    return await _in_uow(read)


async def _rating(identifier: str) -> tuple[str, str] | None:
    """The song's rating, and who gave it."""
    rating = await _stored_rating(identifier)
    return (rating.state, rating.source) if rating else None


async def _rate_by_hand(
    identifier: str, state: PreferenceState | None, at: datetime
) -> None:
    command = SetTrackPreferencesCommand(
        user_id=TEST_USER_ID,
        changes=[PreferenceChange(await _song(identifier), state)],
        preferred_at=at,
    )
    _ = await execute_use_case(
        lambda uow: SetTrackPreferencesUseCase().execute(command, uow),
        user_id=TEST_USER_ID,
    )


async def _like(identifier: str, service: str, at: datetime) -> None:
    song = await _song(identifier)
    _ = await _in_uow(
        lambda uow: uow.get_like_repository().save_track_likes_batch(
            [(song, service, at)], user_id=TEST_USER_ID
        )
    )


async def _tags(identifier: str) -> list[str]:
    song = await _song(identifier)

    async def read(uow: UnitOfWorkProtocol) -> list[str]:
        found = await uow.get_tag_repository().get_tags([song], user_id=TEST_USER_ID)
        return sorted(tag.tag for tag in found.get(song, []))

    return await _in_uow(read)


async def _untag_by_hand(identifier: str, tag: str) -> None:
    song = await _song(identifier)
    removed = await _in_uow(
        lambda uow: uow.get_tag_repository().remove_tags(
            [(song, tag)], user_id=TEST_USER_ID
        )
    )
    assert removed == [(song, tag)]


STAR = ("star", "playlist_assignment")
YAH = ("yah", "playlist_assignment")
HMM = ("hmm", "manual")


async def test_a_song_added_later_is_rated_at_the_next_run(new_fm):
    """Also one that mixd didn't know."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()

    new_fm.remote.songs["p1"] = ["A", "B"]
    result = await _run()

    assert (await _rating("A"), await _rating("B")) == (STAR, STAR)
    assert result.preferences_applied == 1


async def test_what_the_user_changes_afterwards_stays(new_fm):
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    assert await _tags("A") == ["mood:late"]
    await _rate_by_hand("A", "yah", datetime.now(UTC))
    await _untag_by_hand("A", "mood:late")

    result = await _run()

    assert await _rating("A") == ("yah", "manual")
    assert await _tags("A") == []
    assert (result.preferences_applied, result.tags_applied) == (0, 0)


async def test_what_the_user_changed_stays_after_two_songs_are_merged(new_fm):
    """The entry in the playlist now means the other song."""
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    new_fm.remote.songs |= {"p1": ["A"], "p2": ["B"]}
    _ = await _rule(new_fm, "p2", "add_tag", "other")
    _ = await _run()
    await _untag_by_hand("A", "mood:late")
    kept, merged = await _song("B"), await _song("A")

    async def merge(uow: UnitOfWorkProtocol) -> None:
        _ = await uow.get_track_merge_service().merge_tracks(kept, merged, uow)

    await _in_uow(merge)
    _ = await _run()

    assert await _song("A") == kept
    assert await _tags("A") == ["other"]


async def test_adding_a_song_raises_a_rating_by_hand(new_fm):
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs |= {"p1": ["A"], "p2": ["B", "C"]}
    _ = await _rule(new_fm, "p2", "add_tag", "known")
    _ = await _run()
    await _rate_by_hand("B", "yah", datetime.now(UTC))
    await _rate_by_hand("C", "nah", datetime.now(UTC) - timedelta(days=9))

    new_fm.remote.songs["p1"] = ["A", "B"]
    _ = await _run()

    assert await _rating("B") == STAR
    # Nobody put it into the playlist, so nothing says anything against the "nah".
    assert await _rating("C") == ("nah", "manual")


async def test_a_new_rule_leaves_a_song_that_was_turned_down(new_fm):
    """Without a date nobody knows if the user turned it down before or after."""
    _ = await _rule(new_fm, "p2", "add_tag", "known")
    new_fm.remote.songs |= {"p1": ["A", "B"], "p2": ["A", "B"]}
    _ = await _run()
    await _rate_by_hand("A", "nah", datetime.now(UTC) - timedelta(days=9))
    await _rate_by_hand("B", "hmm", datetime.now(UTC))

    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _run()

    assert await _rating("A") == ("nah", "manual")
    assert await _rating("B") == STAR


class _Refusing(FakePlaylistService):
    """Gives no answer about some playlists."""

    silent: frozenset[str] = frozenset()

    async def get_playlist(self, playlist_id: str, *, on_page: object = None):
        if playlist_id in self.silent:
            raise ServiceUnavailableError("New FM did not answer.")
        return await super().get_playlist(playlist_id)


async def test_a_playlist_without_an_answer_changes_nothing(monkeypatch):
    """The other playlists are read all the same, and don't take away what it gave."""
    service = _Refusing(RemotePlaylists({"p1": ["A", "B"], "p2": ["A"], "p3": []}))
    _ = _register(monkeypatch, service)
    _ = await _rule(service, "p1", "set_preference", "star")
    _ = await _rule(service, "p1", "add_tag", "mood:late")
    _ = await _rule(service, "p2", "set_preference", "star")
    _ = await _rule(service, "p2", "add_tag", "mood:late")
    _ = await _run()

    service.silent = frozenset({"p1"})
    service.remote.songs |= {"p1": [], "p2": ["C"]}
    result = await _run()

    assert [str(f.error) for f in result.skipped] == ["New FM did not answer."]
    assert result.assignments_processed == 2
    for song in "ABC":
        assert (await _rating(song), await _tags(song)) == (STAR, ["mood:late"])


class _LeavesTheCatalog(FakePlaylistService):
    """Shows a song that it no longer has under another id, with only its name."""

    def _item(self, song_id: str, position: int) -> ConnectorPlaylistItem:
        shown = super()._item(song_id.removeprefix("i."), position)
        if not song_id.startswith("i."):
            return shown
        name = {"track_name": shown.extras["track_name"]}
        return evolve(shown, connector_track_identifier=song_id, extras=name)


async def test_songs_that_a_service_shows_late_are_not_gone(new_fm):
    """mixd filled the playlist a moment ago, and the service shows the old one."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A", "B"]
    _ = await _run()
    written = await new_fm.get_playlist("p1")
    await _in_uow(
        lambda uow: uow.get_connector_playlist_repository().record_write(
            written, 2, user_id=TEST_USER_ID
        )
    )

    new_fm.remote.songs["p1"] = ["A"]
    result = await _run()

    assert len(result.skipped) == 1
    assert (await _rating("A"), await _rating("B")) == (STAR, STAR)


async def test_without_a_rule_the_service_is_asked_nothing(new_fm):
    result = await _run()

    assert new_fm.asked == []
    assert result.assignments_processed == 0


async def test_two_runs_at_once_handle_each_song_once(new_fm):
    """Such as one by hand while the schedule runs."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]

    first, second = await asyncio.gather(_run(), _run())

    assert first.preferences_applied + second.preferences_applied == 1
    assert (list(first.skipped), list(second.skipped)) == ([], [])
    assert await _rating("A") == STAR


async def test_a_run_waits_while_another_one_stores(new_fm):
    """Both would compare with the same songs, and undo a change made in between."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()

    async def hold(uow: UnitOfWorkProtocol) -> asyncio.Task[object]:
        _ = await uow.get_playlist_assignment_repository().list_for_user(
            user_id=TEST_USER_ID, for_update=True
        )
        run = asyncio.create_task(_run())
        _, waiting = await asyncio.wait({run}, timeout=2)
        assert waiting == {run}
        return run

    run = await _in_uow(hold)
    assert (await run).assignments_processed == 1


async def test_the_run_is_on_record(new_fm):
    """The checkpoint of the sync, and what the list of rules says."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "add_tag", "mood:late")
    new_fm.remote.songs["p1"] = ["A", "A", "B"]
    before = datetime.now(UTC)

    _ = await _run()

    rated, tagged = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().list_summaries(
            user_id=TEST_USER_ID
        )
    )
    assert (rated.playlist_name, rated.action_value, rated.song_count) == (
        "p1",
        "star",
        2,
    )
    assert (tagged.playlist_name, tagged.song_count) == ("p2", 0)
    assert rated.connector_name == "newfm"
    assert rated.accessible
    checkpoints = await _in_uow(
        lambda uow: uow.get_checkpoint_repository().list_for_user(TEST_USER_ID)
    )
    [checkpoint] = [c for c in checkpoints if c.entity_type == "playlist_rules"]
    assert checkpoint.service == "newfm"
    assert rated.last_run_at is not None
    assert tagged.last_run_at is not None
    runs = sorted([rated.last_run_at, tagged.last_run_at])
    assert before < runs[0] < runs[1]
    assert checkpoint.last_timestamp == runs[1]


def _day(number: int) -> str:
    return f"2026-03-{number:02}T00:00:00Z"


async def _replace(
    service: FakePlaylistService,
    playlists: list[str],
    value: PreferenceState,
    choice: ReplacedRatings | None,
) -> CreatePlaylistAssignmentsResult:
    """Make a rating rule as the user does, and say what happens to the old songs."""
    token = StoredToken(access_token="token")
    await get_token_storage().save_token("newfm", TEST_USER_ID, token)
    command = CreatePlaylistAssignmentsCommand(
        user_id=TEST_USER_ID,
        connector_playlist_ids=[await _cached(service, p) for p in playlists],
        action_type="set_preference",
        raw_action_value=value,
        replaced_ratings=choice,
    )
    return await execute_use_case(
        lambda uow: CreatePlaylistAssignmentsUseCase().execute(command, uow),
        user_id=TEST_USER_ID,
    )


async def _preview(
    service: FakePlaylistService, playlists: list[str], value: PreferenceState
) -> PreviewPlaylistAssignmentsResult:
    command = PreviewPlaylistAssignmentsCommand(
        user_id=TEST_USER_ID,
        connector_playlist_ids=[await _cached(service, p) for p in playlists],
        raw_action_value=value,
    )
    return await execute_use_case(
        lambda uow: PreviewPlaylistAssignmentsUseCase().execute(command, uow),
        user_id=TEST_USER_ID,
    )


async def _remove(rule: UUID) -> None:
    removed = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().remove_assignment(
            rule, user_id=TEST_USER_ID
        )
    )
    assert removed


async def _restore(rule: UUID) -> None:
    command = RestorePlaylistAssignmentCommand(TEST_USER_ID, rule)
    _ = await execute_use_case(
        lambda uow: RestorePlaylistAssignmentUseCase().execute(command, uow),
        user_id=TEST_USER_ID,
    )


async def _listed(playlist: str = "p1") -> PlaylistRuleSummary:
    """The one rule of a playlist, as the list of rules shows it."""
    rules = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().list_summaries(
            user_id=TEST_USER_ID
        )
    )
    [rule] = [rule for rule in rules if rule.playlist_name == playlist]
    return rule


async def _merge(kept: str, gone: str) -> None:
    ids = await _song(kept), await _song(gone)
    _ = await _in_uow(lambda uow: uow.get_track_merge_service().merge_tracks(*ids, uow))


async def _likes_to_change(service: str) -> tuple[int, int]:
    """How many likes an export would send there, and take back."""
    to_send, to_take_back = await _in_uow(
        lambda uow: count_exports([service], uow, user_id=TEST_USER_ID)
    )
    return to_send[service], to_take_back[service]


async def test_a_song_that_leaves_keeps_its_rating_and_tag(new_fm):
    """Also when the playlist is emptied, and when a removed rule gave them."""
    rule = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    new_fm.remote.songs["p1"] = ["A", "B"]
    _ = await _run()

    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    await _remove(rule)
    new_fm.remote.songs["p1"] = []
    _ = await _run()

    for song in "AB":
        assert (await _rating(song), await _tags(song)) == (STAR, ["mood:late"])
    assert await _likes_to_change("lastfm") == (2, 0)


async def test_a_song_that_comes_back_without_a_date_is_not_new(new_fm):
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime.now(UTC))
    await _untag_by_hand("A", "mood:late")

    for songs in ([], ["A"]):
        new_fm.remote.songs["p1"] = songs
        _ = await _run()

    assert (await _rating("A"), await _tags("A")) == (HMM, [])


async def test_a_song_that_was_added_again_is_new(new_fm):
    """The service says so with a later date, and the user's Hmm is older."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    new_fm.remote.songs["p1"] = ["A"]
    new_fm.dates["A"] = _day(1)
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime(2026, 3, 2, tzinfo=UTC))
    await _untag_by_hand("A", "mood:late")
    _ = await _run()
    assert (await _rating("A"), await _tags("A")) == (HMM, [])

    new_fm.dates["A"] = _day(3)
    _ = await _run()
    assert (await _rating("A"), await _tags("A")) == (STAR, ["mood:late"])

    # Once: the later date is on record now.
    await _rate_by_hand("A", "hmm", datetime(2026, 3, 4, tzinfo=UTC))
    _ = await _run()
    assert await _rating("A") == HMM
    assert (await _listed_song_counts()) == {1}


async def test_a_first_date_is_compared_with_the_run_that_handled_the_song(new_fm):
    """The service gave none then, so only what came after that run is new."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    now = datetime.now(UTC)
    await _rate_by_hand("A", "hmm", now)

    new_fm.dates["A"] = (now - timedelta(days=1)).isoformat()
    _ = await _run()
    assert await _rating("A") == HMM

    new_fm.dates["A"] = (now + timedelta(days=1)).isoformat()
    _ = await _run()
    assert await _rating("A") == STAR


async def _listed_song_counts() -> set[int]:
    rules = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().list_summaries(
            user_id=TEST_USER_ID
        )
    )
    return {rule.song_count for rule in rules}


async def test_a_date_decides_if_a_song_was_turned_down_since(new_fm):
    """Without one, a Nah or Skip by hand always stands, also on a later run."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "add_tag", "known")
    new_fm.remote.songs |= {"p1": [], "p2": ["before", "after", "undated"]}
    _ = await _run()
    for song in new_fm.remote.songs["p2"]:
        await _rate_by_hand(song, "nah", datetime(2026, 3, 5, tzinfo=UTC))

    new_fm.remote.songs["p1"] = ["before", "after", "undated"]
    new_fm.dates |= {"before": _day(4), "after": _day(6)}
    _ = await _run()

    assert await _rating("before") == ("nah", "manual")
    assert await _rating("after") == STAR
    assert await _rating("undated") == ("nah", "manual")


class _MaybeEmpty(FakePlaylistService):
    """Answers for a playlist as Apple does with a 404: deleted, or empty."""

    unsure = False

    async def get_playlist(self, playlist_id: str, *, on_page: object = None):
        if self.unsure:
            return evolve(
                self._playlist(playlist_id, tracks_known=False), maybe_empty=True
            )
        return await super().get_playlist(playlist_id)


class _Gone(FakePlaylistService):
    """Answers that the user has no such playlist."""

    unsure = False

    async def get_playlist(self, playlist_id: str, *, on_page: object = None):
        if self.unsure:
            raise PlaylistAccessRefusedError("New FM", playlist_id)
        return await super().get_playlist(playlist_id)


@pytest.mark.parametrize("kind", [_MaybeEmpty, _Gone])
async def test_a_playlist_that_is_gone_is_said_once_on_its_rule(
    monkeypatch, kind: type[_MaybeEmpty | _Gone]
):
    """It is no run and no error, and the rule forgets nothing."""
    service = _register(monkeypatch, kind(RemotePlaylists({"p1": ["A"]})))
    _ = await _rule(service, "p1", "set_preference", "star")
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime.now(UTC))
    ran = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().list_for_user(
            user_id=TEST_USER_ID
        )
    )

    service.unsure = True
    first = await _run()
    [gone] = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().list_summaries(
            user_id=TEST_USER_ID
        )
    )
    _ = await _run()
    [still_gone] = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().list_summaries(
            user_id=TEST_USER_ID
        )
    )
    assert (list(first.skipped), first.assignments_processed) == ([], 0)
    assert gone.last_run_at == ran[0].last_run_at
    assert gone.last_run_at is not None
    assert gone.unreadable_since is not None
    assert gone.unreadable_since > gone.last_run_at
    assert still_gone.unreadable_since == gone.unreadable_since

    service.unsure = False
    _ = await _run()
    assert (await _listed()).unreadable_since is None
    assert await _rating("A") == HMM


async def test_a_run_keeps_the_latest_name_of_the_playlist_with_its_rule(new_fm):
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.names["p1"] = "Road Trip"
    _ = await _run()
    await forget_playlist_access("newfm", user_id=TEST_USER_ID)

    [rule] = await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().list_summaries(
            user_id=TEST_USER_ID
        )
    )

    assert (rule.playlist_name, rule.accessible) == ("Road Trip", False)


async def test_a_song_that_was_unreadable_for_a_while_is_not_new(monkeypatch):
    """mixd can have another title for it, so a name says nothing."""
    service = _register(monkeypatch, _LeavesTheCatalog(RemotePlaylists({"p1": ["A"]})))
    _ = await _rule(service, "p1", "set_preference", "star")
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime.now(UTC))

    for entry in ("i.A", "?", "B", "A"):
        service.remote.songs["p1"] = [entry]
        _ = await _run()

    assert await _rating("A") == HMM


async def test_only_an_entry_that_was_matched_gets_something(monkeypatch):
    """A song that only might be there gets nothing from a rule made since."""
    service = _register(
        monkeypatch, _LeavesTheCatalog(RemotePlaylists({"p1": ["A", "B", "C"]}))
    )
    _ = await _rule(service, "p1", "set_preference", "star")
    _ = await _run()
    service.remote.songs["p1"] = ["i.A", "?", "C"]
    _ = await _rule(service, "p1", "add_tag", "new")

    _ = await _run()

    assert [await _tags(song) for song in "ABC"] == [[], [], ["new"]]


async def test_a_merge_keeps_what_was_handled_for_either_song(new_fm):
    """The service gave "A" another id, which mixd took for another song."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    new_fm.remote.songs["p1"] = ["A"]
    new_fm.dates |= {"A": _day(1), "A2": _day(5)}
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime(2026, 3, 2, tzinfo=UTC))
    await _untag_by_hand("A", "mood:late")
    new_fm.remote.songs["p1"] = ["A2"]
    _ = await _run()
    assert await _rating("A2") == STAR
    await _untag_by_hand("A2", "mood:late")

    await _merge("A", "A2")
    _ = await _run()
    assert (await _rating("A"), await _tags("A")) == (HMM, [])

    # The later of the two dates counts.
    new_fm.dates["A2"] = _day(4)
    _ = await _run()
    assert await _rating("A") == HMM
    new_fm.dates["A2"] = _day(6)
    _ = await _run()
    assert await _rating("A") == STAR


async def test_a_merge_while_a_run_stores_does_not_end_it(new_fm, monkeypatch):
    """The run reads its songs again, and goes on."""
    new_fm.remote.songs |= {"p1": ["A"], "p2": ["A", "B"]}
    _ = await _rule(new_fm, "p2", "add_tag", "known")
    _ = await _run()
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    read, merged = TrackPreferenceRepository.get_preferences, False

    async def merge_first(self: TrackPreferenceRepository, *args: Any, **kwargs: Any):
        nonlocal merged
        if not merged:
            merged = True
            await _merge("B", "A")
        return await read(self, *args, **kwargs)

    monkeypatch.setattr(TrackPreferenceRepository, "get_preferences", merge_first)
    result = await _run()

    assert merged
    assert list(result.skipped) == []
    assert await _song("A") == await _song("B")
    assert await _rating("B") == STAR


async def test_a_first_rating_by_hand_while_a_run_stores_wins(new_fm, monkeypatch):
    """No lock holds a rating that isn't there yet."""
    new_fm.remote.songs |= {"p1": ["A"]}
    _ = await _rule(new_fm, "p1", "add_tag", "known")
    _ = await _run()
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    read, rated = TrackPreferenceRepository.get_preferences, False

    async def then_the_user_rates(
        self: TrackPreferenceRepository, *args: Any, **kwargs: Any
    ):
        nonlocal rated
        found = await read(self, *args, **kwargs)
        if not rated:
            rated = True
            await _rate_by_hand("A", "nah", datetime.now(UTC))
        return found

    monkeypatch.setattr(
        TrackPreferenceRepository, "get_preferences", then_the_user_rates
    )
    result = await _run()

    assert rated
    assert result.preferences_applied == 0
    assert await _rating("A") == ("nah", "manual")


class _Slow(FakePlaylistService):
    """Waits once before it answers about a playlist."""

    def __init__(self, remote: RemotePlaylists) -> None:
        super().__init__(remote)
        self.waits_at: str | None = None
        self.reached, self.gate = asyncio.Event(), asyncio.Event()

    async def get_playlist(self, playlist_id: str, *, on_page: object = None):
        answer = await super().get_playlist(playlist_id)
        if playlist_id == self.waits_at:
            self.waits_at = None
            self.reached.set()
            _ = await self.gate.wait()
        return answer


async def test_a_slow_run_with_an_old_answer_makes_no_song_new(monkeypatch):
    service = _register(monkeypatch, _Slow(RemotePlaylists({"p1": ["A"], "p2": []})))
    _ = await _rule(service, "p1", "set_preference", "star")
    _ = await _rule(service, "p1", "add_tag", "mood:late")
    _ = await _run()
    service.waits_at = "p1"
    async with asyncio.TaskGroup() as tasks:
        _ = tasks.create_task(_run())
        _ = await service.reached.wait()
        service.remote.songs["p1"] = ["A", "B"]
        other = tasks.create_task(_run())
        # The read of one playlist waits for the other, as a write would.
        _ = await asyncio.wait({other}, timeout=1)
        service.gate.set()
    assert await _rating("B") == STAR
    await _rate_by_hand("B", "hmm", datetime.now(UTC))
    await _untag_by_hand("B", "mood:late")

    _ = await _run()

    assert (await _rating("B"), await _tags("B")) == (HMM, [])


async def test_a_run_stores_each_playlist_when_it_is_done(monkeypatch):
    """So a run that is stopped keeps what it did."""
    by_name = partial(list.sort, key=itemgetter(1))
    monkeypatch.setattr("random.shuffle", by_name)
    service = _register(monkeypatch, _Slow(RemotePlaylists({"p1": ["A"], "p2": ["B"]})))
    _ = await _rule(service, "p1", "set_preference", "star")
    _ = await _rule(service, "p2", "set_preference", "star")
    service.waits_at = "p2"
    run = asyncio.create_task(_run())
    _ = await service.reached.wait()

    assert await _rating("A") == STAR
    _ = run.cancel()
    with pytest.raises(asyncio.CancelledError):
        _ = await run


async def test_a_run_ends_at_its_time_limit_and_the_next_one_goes_on(new_fm):
    for playlist in ("p1", "p2", "p3"):
        _ = await _rule(new_fm, playlist, "set_preference", "star")
    seconds = count(step=60)
    command = ApplyPlaylistAssignmentsCommand(
        user_id=TEST_USER_ID, service="newfm", time_limit=timedelta(minutes=1)
    )

    async def limited() -> tuple[int, int]:
        result = await execute_use_case(
            lambda uow: ApplyPlaylistAssignmentsUseCase(
                clock=lambda: float(next(seconds))
            ).execute(command, uow),
            user_id=TEST_USER_ID,
        )
        return result.assignments_processed, result.playlists_left

    async def has_waiting() -> bool:
        rules = [await _listed(playlist) for playlist in ("p1", "p2", "p3")]
        return any(rule.last_run_at is None for rule in rules)

    assert await limited() == (1, 2)
    await _until_not(has_waiting, limited)


async def _until_not(
    waiting: Callable[[], Awaitable[bool]], run: Callable[[], Awaitable[object]]
) -> None:
    """Run again until nothing waits. The order is random, so 50 runs are plenty."""
    for _again in range(50):
        if not await waiting():
            return
        _ = await run()
    pytest.fail("a playlist never got its turn")


async def test_a_playlist_that_fails_each_time_holds_back_no_other(monkeypatch):
    """It has no run, and each run has time for one playlist."""
    service = _Refusing(RemotePlaylists({"p1": ["A"], "p2": ["B"]}))
    _ = _register(monkeypatch, service)
    for playlist in ("p1", "p2"):
        _ = await _rule(service, playlist, "set_preference", "star")
    service.silent = frozenset({"p1"})
    seconds = count(step=60)
    command = ApplyPlaylistAssignmentsCommand(
        user_id=TEST_USER_ID, service="newfm", time_limit=timedelta(minutes=1)
    )

    async def limited() -> object:
        return await execute_use_case(
            lambda uow: ApplyPlaylistAssignmentsUseCase(
                clock=lambda: float(next(seconds))
            ).execute(command, uow),
            user_id=TEST_USER_ID,
        )

    async def has_waiting() -> bool:
        return (await _listed("p2")).last_run_at is None

    await _until_not(has_waiting, limited)
    assert await _rating("B") == STAR


async def test_the_strongest_rule_wins_over_all_playlists_of_a_run(new_fm):
    """Each playlist is stored on its own, and sees what the one before gave."""
    _ = await _rule(new_fm, "p3", "add_tag", "known")
    new_fm.remote.songs["p3"] = ["A"]
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime.now(UTC))
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "set_preference", "yah")
    new_fm.remote.songs |= {"p1": ["A"], "p2": ["A"]}

    _ = await _run()

    assert await _rating("A") == STAR


async def test_a_removed_rule_comes_back_as_it_was(new_fm):
    """What it handled stays handled, and a song added in between is still new."""
    rule = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime.now(UTC))
    before = await _listed()
    new_fm.remote.songs["p1"] = ["A", "B"]

    await _remove(rule)
    assert (await _run()).assignments_processed == 0
    await _restore(rule)

    assert await _listed() == before
    _ = await _run()
    assert (await _rating("A"), await _rating("B")) == (HMM, STAR)


async def test_a_rule_that_is_made_again_by_hand_starts_afresh(new_fm):
    rule = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime.now(UTC))

    await _remove(rule)
    again = await _rule(new_fm, "p1", "set_preference", "star")
    assert (await _listed()).id == again
    _ = await _run()

    assert await _rating("A") == STAR


async def test_a_replaced_rule_says_which_songs_it_rated_and_changes_them(new_fm):
    """Only the songs that still have its rating, and that no other rule rates so."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "set_preference", "star")
    _ = await _rule(new_fm, "p3", "add_tag", "known")
    new_fm.remote.songs |= {
        "p1": ["A", "by hand", "lowered", "left", "both"],
        "p2": ["both"],
        "p3": ["stranger"],
    }
    new_fm.dates["A"] = _day(1)
    _ = await _run()
    new_fm.remote.songs["p1"].remove("left")
    for song, state in (("by hand", "star"), ("lowered", "hmm"), ("stranger", "star")):
        await _rate_by_hand(song, state, datetime.now(UTC))
    await _like("A", "lastfm", datetime(2026, 3, 1, tzinfo=UTC))

    shown = await _preview(new_fm, ["p1"], "nah")
    assert [(r.playlist_name, r.action_value) for r in shown.replaces] == [
        ("p1", "star")
    ]
    made = await _replace(new_fm, ["p1"], "nah", "change")
    _ = await _run()

    # "A" and "left".
    assert (shown.song_count, made.changed_count) == (2, 2)
    nah = ("nah", "playlist_assignment")
    assert [await _rating(song) for song in ("A", "left")] == [nah, nah]
    assert await _rating("by hand") == ("star", "manual")
    assert await _rating("lowered") == HMM
    assert await _rating("both") == STAR
    assert await _rating("stranger") == ("star", "manual")
    # The song was added then, and nobody rated it by hand, so its like stays.
    changed = await _stored_rating("A")
    assert changed is not None
    assert changed.preferred_at == datetime(2026, 3, 1, tzinfo=UTC)
    assert (await _likes_to_change("lastfm"))[1] == 0


async def test_kept_ratings_stay_and_songs_added_later_get_the_new_one(new_fm):
    """The new rule takes over what the old one handled, so no old song is new."""
    _ = await _rule(new_fm, "p1", "set_preference", "yah")
    new_fm.remote.songs["p1"] = ["A", "lowered"]
    _ = await _run()
    await _rate_by_hand("lowered", "hmm", datetime.now(UTC))

    made = await _replace(new_fm, ["p1"], "star", "keep")
    new_fm.remote.songs["p1"].append("B")
    _ = await _run()

    assert made.changed_count == 0
    assert await _rating("A") == YAH
    assert await _rating("lowered") == HMM
    assert await _rating("B") == STAR


async def test_a_replacement_without_the_choice_changes_nothing(new_fm):
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()

    with pytest.raises(ValueError, match=r"p1.*star"):
        _ = await _replace(new_fm, ["p1", "p2"], "yah", None)
    assert (await _listed()).action_value == "star"

    # Nothing is replaced here: the same rating, and a playlist without a rule.
    shown = await _preview(new_fm, ["p1", "p2"], "star")
    assert (list(shown.replaces), shown.song_count) == ([], 0)
    assert (await _replace(new_fm, ["p1", "p2"], "star", None)).created == 1


async def test_a_replacement_without_a_song_to_change_needs_no_choice(new_fm):
    """The user rated the only song by hand since."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    await _rate_by_hand("A", "hmm", datetime.now(UTC))

    made = await _replace(new_fm, ["p1"], "yah", None)

    assert (made.created, made.changed_count) == (1, 0)
    assert (await _listed()).action_value == "yah"
    assert await _rating("A") == HMM


async def test_two_rules_replaced_at_once_count_a_song_once(new_fm):
    """And neither is another rule that stays."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "set_preference", "star")
    new_fm.remote.songs |= {"p1": ["A", "B"], "p2": ["A"]}
    _ = await _run()

    shown = await _preview(new_fm, ["p1", "p2"], "yah")
    made = await _replace(new_fm, ["p1", "p2"], "yah", "change")

    assert (len(shown.replaces), shown.song_count, made.changed_count) == (2, 2, 2)
    assert [await _rating(song) for song in "AB"] == [YAH, YAH]
