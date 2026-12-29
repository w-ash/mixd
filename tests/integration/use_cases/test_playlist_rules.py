"""Playlist rules, from the sync down to the ratings and tags that they give.

"newfm" has the playlists p1, p2 and p3. Each test says which songs they hold. The
service gives no dates, as Apple Music.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from attrs import evolve
import pytest

from src.application.runner import execute_use_case
from src.application.use_cases.apply_playlist_assignments import (
    run_apply_playlist_assignments,
)
from src.application.use_cases.export_likes import count_exports
from src.application.use_cases.set_track_preferences import (
    PreferenceChange,
    SetTrackPreferencesCommand,
    SetTrackPreferencesUseCase,
)
from src.domain.entities.playlist import ConnectorPlaylistItem
from src.domain.entities.playlist_assignment import AssignmentActionType
from src.domain.entities.preference import PreferenceState, TrackPreference
from src.domain.exceptions import ServiceUnavailableError
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from tests.fixtures.db_seeds import commit_playlist_rule
from tests.fixtures.service_playlists import (
    FakePlaylistService,
    RemotePlaylists,
    fake_playlists_config,
)
from tests.fixtures.tenants import TEST_USER_ID

pytestmark = pytest.mark.usefixtures("empty_database")


@pytest.fixture
def new_fm(monkeypatch: pytest.MonkeyPatch) -> FakePlaylistService:
    """Adds the service "newfm" to the registry."""
    service = FakePlaylistService(RemotePlaylists({"p1": [], "p2": [], "p3": []}))
    registry = discover_connectors() | {"newfm": fake_playlists_config(service)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    return service


async def _in_uow[T](work: Callable[[UnitOfWorkProtocol], Awaitable[T]]) -> T:
    async def run(uow: UnitOfWorkProtocol) -> T:
        async with uow:
            result = await work(uow)
            await uow.commit()
            return result

    return await execute_use_case(run, user_id=TEST_USER_ID)


async def _rule(
    service: FakePlaylistService,
    playlist: str,
    action_type: AssignmentActionType,
    value: str,
    *,
    only_later: bool = False,
) -> UUID:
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

    return await commit_playlist_rule(
        TEST_USER_ID,
        await _in_uow(cache),
        action_type,
        value,
        only_later=only_later,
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
        source="manual",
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


async def test_a_song_that_moves_between_two_star_playlists_stays_a_star(new_fm):
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    assert await _rating("A") == STAR

    new_fm.remote.songs |= {"p1": [], "p2": ["A"]}
    _ = await _run()

    assert await _rating("A") == STAR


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


async def test_a_song_turned_down_before_it_was_added_gets_the_rating(new_fm):
    """No date, but it was not there at the last run."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "add_tag", "known")
    new_fm.remote.songs |= {"p1": ["A"], "p2": ["B"]}
    _ = await _run()
    await _rate_by_hand("B", "nah", datetime.now(UTC) - timedelta(days=9))

    new_fm.remote.songs["p1"] = ["A", "B"]
    _ = await _run()

    assert await _rating("B") == STAR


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


async def test_a_song_that_left_gets_what_still_speaks_for_it(new_fm):
    """Another rule, else a like, else nothing. A rating by hand stays."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "set_preference", "yah")
    _ = await _rule(new_fm, "p3", "set_preference", "hmm")
    liked_at = datetime(2020, 5, 1, tzinfo=UTC)
    new_fm.remote.songs |= {
        "p1": ["held", "liked", "bare", "mine", "stays"],
        "p2": ["held"],
        "p3": ["held", "liked"],
    }
    _ = await _run()
    await _like("liked", "spotify", liked_at)
    # mixd reads no likes from Last.fm, so one there says nothing.
    await _like("bare", "lastfm", liked_at)
    await _rate_by_hand("mine", "star", datetime.now(UTC))

    new_fm.remote.songs["p1"] = ["stays"]
    result = await _run()

    assert await _rating("held") == YAH
    assert await _rating("liked") == ("yah", "service_import")
    assert await _rating("bare") is None
    assert await _rating("mine") == ("star", "manual")
    assert await _rating("stays") == STAR
    assert result.preferences_cleared == 3

    liked = await _stored_rating("liked")
    assert liked is not None
    assert liked.preferred_at == liked_at


async def test_a_rating_by_hand_comes_back_when_the_song_leaves(new_fm):
    """The last one from before the rule, unless the user took it off again."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "add_tag", "known")
    songs = ["back", "cleared", "held"]
    new_fm.remote.songs["p2"] = songs
    _ = await _run()
    rated_at = datetime(2026, 3, 1, tzinfo=UTC)
    for song in songs:
        await _rate_by_hand(song, "hmm", rated_at - timedelta(days=9))
        await _rate_by_hand(song, "yah", rated_at)
        await _like(song, "spotify", rated_at)
    await _rate_by_hand("cleared", None, datetime.now(UTC))

    new_fm.remote.songs["p1"] = songs
    _ = await _run()
    assert {await _rating(song) for song in songs} == {STAR}
    _ = await _rule(new_fm, "p3", "set_preference", "yah")
    new_fm.remote.songs |= {"p1": [], "p3": ["held"]}
    _ = await _run()

    assert await _rating("back") == ("yah", "manual")
    back = await _stored_rating("back")
    assert back is not None
    assert back.preferred_at == rated_at
    assert await _rating("cleared") == ("yah", "service_import")
    assert await _rating("held") == YAH

    # A second time as well: what came back is still the user's own rating.
    new_fm.remote.songs["p1"] = ["back"]
    _ = await _run()
    assert await _rating("back") == STAR
    new_fm.remote.songs["p1"] = []
    _ = await _run()
    assert await _rating("back") == ("yah", "manual")


async def test_a_tag_stays_while_another_rule_gives_it(new_fm):
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    _ = await _rule(new_fm, "p2", "add_tag", "mood:late")
    new_fm.remote.songs |= {"p1": ["A", "B"], "p2": ["A"]}
    _ = await _run()

    new_fm.remote.songs["p1"] = []
    result = await _run()

    assert (await _tags("A"), await _tags("B")) == (["mood:late"], [])
    assert result.tags_cleared == 1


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
    registry = discover_connectors() | {"newfm": fake_playlists_config(service)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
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


@pytest.mark.parametrize(
    ("entries", "kept"),
    [
        # "A" is there by its name, and "B" is not.
        (["i.A", "C"], {"A", "C"}),
        # The first entry doesn't say what it is, so both can be there.
        (["?", "C"], {"A", "B", "C"}),
    ],
)
async def test_a_song_that_can_still_be_there_loses_nothing(
    monkeypatch, entries: list[str], kept: set[str]
):
    service = _LeavesTheCatalog(RemotePlaylists({"p1": ["A", "B", "C"]}))
    registry = discover_connectors() | {"newfm": fake_playlists_config(service)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    _ = await _rule(service, "p1", "set_preference", "star")
    _ = await _run()

    service.remote.songs["p1"] = entries
    _ = await _run()

    assert {song for song in "ABC" if await _rating(song) == STAR} == kept
    # It is handled only once, also when the service shows it again.
    service.remote.songs["p1"] = ["A", "C"]
    assert (await _run()).preferences_applied == 0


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


async def test_removing_a_rule_keeps_what_it_gave(new_fm):
    rule = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p1", "add_tag", "mood:late")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()

    await _in_uow(
        lambda uow: uow.get_playlist_assignment_repository().delete_assignment(
            rule, user_id=TEST_USER_ID
        )
    )
    new_fm.remote.songs["p1"] = []
    _ = await _run()

    assert (await _rating("A"), await _tags("A")) == (STAR, [])


async def test_a_rule_that_comes_back_leaves_the_songs_that_are_there(monkeypatch):
    """The user changed their mind about removing it, and about two songs before."""
    service = _Refusing(RemotePlaylists({"p1": ["A", "B", "C"], "p2": [], "p3": []}))
    registry = discover_connectors() | {"newfm": fake_playlists_config(service)}
    monkeypatch.setattr(discovery, "_connectors_cache", registry)
    rules = [
        await _rule(service, "p1", "set_preference", "star"),
        await _rule(service, "p1", "add_tag", "mood:late"),
    ]
    _ = await _run()
    await _rate_by_hand("A", "yah", datetime.now(UTC))
    await _untag_by_hand("A", "mood:late")

    async def remove(uow: UnitOfWorkProtocol) -> None:
        for rule in rules:
            _ = await uow.get_playlist_assignment_repository().delete_assignment(
                rule, user_id=TEST_USER_ID
            )

    await _in_uow(remove)
    _ = await _rule(service, "p1", "set_preference", "star", only_later=True)
    _ = await _rule(service, "p1", "add_tag", "mood:late", only_later=True)

    # The service is down at first, so this run learns nothing.
    service.silent = frozenset({"p1"})
    _ = await _run()
    service.silent = frozenset()
    back = await _run()
    assert (back.preferences_applied, back.tags_applied) == (0, 0)
    assert (await _rating("A"), await _tags("A")) == (("yah", "manual"), [])

    service.remote.songs["p1"] = ["A", "C", "D"]
    _ = await _run()

    assert (await _rating("A"), await _tags("A")) == (("yah", "manual"), [])
    assert (await _rating("C"), await _tags("C")) == (STAR, ["mood:late"])
    assert (await _rating("D"), await _tags("D")) == (STAR, ["mood:late"])
    # It left, and the rule is what gave it both.
    assert (await _rating("B"), await _tags("B")) == (None, [])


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
    assert rated.last_run_at == tagged.last_run_at == checkpoint.last_timestamp
    assert checkpoint.last_timestamp >= before


async def _likes_to_change(service: str) -> tuple[int, int]:
    """How many likes an export would send there, and take back."""
    to_send, to_take_back = await _in_uow(
        lambda uow: count_exports([service], uow, user_id=TEST_USER_ID)
    )
    return to_send[service], to_take_back[service]


async def test_a_rule_that_rated_a_song_since_keeps_its_like(new_fm):
    """Last.fm takes only Stars. The rule spoke after the user, also when it is gone."""
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    _ = await _rule(new_fm, "p2", "add_tag", "known")
    new_fm.remote.songs["p2"] = ["A"]
    _ = await _run()
    await _rate_by_hand("A", "star", datetime.now(UTC) - timedelta(days=1))
    await _like("A", "lastfm", datetime.now(UTC) - timedelta(days=1))
    await _rate_by_hand("A", "yah", datetime.now(UTC))
    assert await _likes_to_change("lastfm") == (0, 1)

    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    assert await _rating("A") == STAR
    assert await _likes_to_change("lastfm") == (0, 0)

    new_fm.remote.songs["p1"] = []
    _ = await _run()
    assert await _rating("A") == ("yah", "manual")
    assert await _likes_to_change("lastfm") == (0, 0)


async def test_a_star_of_a_rule_is_sent_only_while_the_rule_gives_it(new_fm):
    _ = await _rule(new_fm, "p1", "set_preference", "star")
    new_fm.remote.songs["p1"] = ["A"]
    _ = await _run()
    assert await _likes_to_change("lastfm") == (1, 0)

    new_fm.remote.songs["p1"] = []
    _ = await _run()
    assert await _likes_to_change("lastfm") == (0, 0)
