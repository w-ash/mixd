"""One contract suite for every registered connector.

A connector declares what it can do. These tests run over the registry, so a new
connector is covered without an edit here: what it declares has to work, and it
has to go by one name.
"""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
import inspect
from pathlib import Path
import random
import time
from typing import get_args
from unittest.mock import AsyncMock
from uuid import NAMESPACE_OID, UUID, uuid5

from attrs import evolve
import httpx2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application import runner
from src.application.connector_protocols import CAPABILITY_BACKING, PlaylistReader
from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.operation_groups import (
    SYNC_GROUPS,
    OperationGroup,
    operation_types_in,
)
from src.application.use_cases._shared.sync_targets import (
    sync_operation_type,
    sync_targets,
)
from src.application.use_cases.sync_checkpoints import get_sync_checkpoint_statuses
from src.application.workflows.context import ConnectorRegistryImpl
from src.config import settings
from src.config.settings import CredentialsConfig
from src.domain.entities import ConnectorArtistCredit, OperationResult, Track
from src.domain.entities.album_facts import AlbumCover
from src.domain.entities.connector import (
    CREDENTIAL_AUTH_METHODS,
    Capability,
    ConnectionState,
)
from src.domain.entities.likes import LikeToRemove
from src.domain.entities.playback import PlaybackAction
from src.domain.entities.playlist import ConnectorPlaylist
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.preference import TrackPreference
from src.domain.exceptions import (
    ConnectorAuthRequiredError,
    ConnectorSyncError,
    NoActiveDeviceError,
    PlaybackRefusedError,
    PlaylistMayExistError,
    RequestTurnedAwayError,
    ServiceUnavailableError,
)
from src.domain.matching.album_enrichment import TrackPosition
from src.domain.playlist.edits import PlaylistSlot, SongsAdded, plan_whole_song_edits
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors._shared import connections, http_client
from src.infrastructure.connectors._shared.connector_status import get_connector_status
from src.infrastructure.connectors._shared.external_urls import (
    connector_playlist_url,
)
from src.infrastructure.connectors._shared.inward_track_resolver import (
    InwardTrackResolver,
    WritePlanningResolver,
)
from src.infrastructure.connectors._shared.matching_provider import BaseMatchingProvider
from src.infrastructure.connectors._shared.rate_limiting import ConnectorRateLimiter
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.connectors.protocols import ConnectorConfig, SignInRules
from src.infrastructure.connectors.spotify import player as spotify_player
from src.infrastructure.persistence.database.user_context import user_context
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from src.infrastructure.services.play_import_registry import PlayImportServiceRegistry
from src.interface.api.schemas.cache_tags import touches_for
from tests.fixtures import make_connector_playlist, make_mock_uow, make_track
from tests.fixtures.connector_transport import recording
from tests.fixtures.service_albums import (
    ALBUM_ID,
    SECOND_SONG_ID,
    SERVICE_LOOKUPS,
    SONG_ID,
)
from tests.fixtures.service_likes import (
    SERVICE_LIKES,
    FakeLikesService,
    FakeSearch,
    RemoteLikes,
)
from tests.fixtures.service_players import PLAYING_SONG_ID, SERVICE_PLAYERS
from tests.fixtures.service_playlists import (
    OWN_FILE,
    SERVICE_PLAYLISTS,
    UNREADABLE,
    RemotePlaylists,
)
from tests.fixtures.service_plays import SERVICE_PLAYS
from tests.fixtures.service_search import SERVICE_SEARCH
from tests.fixtures.service_songs import SERVICE_SONGS, Song
from tests.fixtures.tenants import TEST_USER_ID, acting_as

_CONNECTORS = sorted(discover_connectors())
_WITH_SIGN_IN = [
    name
    for name in _CONNECTORS
    if discover_connectors()[name]["auth_method"] in CREDENTIAL_AUTH_METHODS
]


@pytest.fixture(autouse=True)
def _as_user() -> Iterator[None]:
    """A connector reads its user when it is built."""
    with user_context(TEST_USER_ID):
        yield


def _unbacked(config: ConnectorConfig) -> set[Capability]:
    """The capabilities that a connector declares with nothing behind them."""
    connector = config["factory"]()
    importers = config.get("play_importer_factories", {})

    def is_backed(capability: Capability) -> bool:
        backing = CAPABILITY_BACKING[capability]
        if isinstance(backing, str):
            return backing in importers
        return isinstance(connector, backing)

    return {c for c in config["capabilities"] if not is_backed(c)}


class TestCapabilities:
    """What a connector declares is what it can do."""

    @pytest.mark.parametrize("name", _CONNECTORS)
    def test_everything_a_connector_declares_has_something_behind_it(self, name: str):
        assert _unbacked(discover_connectors()[name]) == set()

    def test_a_connector_with_nothing_behind_its_capabilities_is_found(self):
        spotify = discover_connectors()["spotify"]
        hollow = spotify | {"factory": object, "play_importer_factories": {}}

        assert _unbacked(hollow) == spotify["capabilities"]

    def test_every_capability_is_in_the_table(self):
        assert set(CAPABILITY_BACKING) == set(get_args(Capability.__value__))

    def test_a_port_belongs_to_one_capability(self):
        """The resolvers find the capability by its port."""
        assert len(set(CAPABILITY_BACKING.values())) == len(CAPABILITY_BACKING)


class TestRegistry:
    """A workflow gets each connector by its name."""

    def test_every_registered_connector_constructs_once_per_registry(self):
        """A workflow run reuses one HTTP pool per connector."""
        registry = ConnectorRegistryImpl("test-user")

        for name in registry.list_connectors():
            first = registry.get_connector(name)
            assert registry.get_connector(name) is first, name

    def test_an_unknown_connector_is_named_in_the_error(self):
        registry = ConnectorRegistryImpl("test-user")

        with pytest.raises(ValueError, match="Unknown connector: nonexistent"):
            registry.get_connector("nonexistent")


class _FakeService(FakeLikesService):
    """Answers every port that a sync uses, and remembers what it was asked."""

    async def import_plays(self, uow, params, **_):
        self.asked.append("plays")
        return OperationResult(operation_name="plays"), []

    # The one playlist that it has.
    playlist = make_connector_playlist([])

    async def fetch_user_playlists(self) -> list[ConnectorPlaylist]:
        return [self.playlist]

    async def get_playlist(self, *_: object, **__: object) -> ConnectorPlaylist:
        self.asked.append("playlist_rules")
        return self.playlist

    def parse_playlist_identifier(self, raw_input: str) -> str:
        return raw_input


_SYNC_CAPABILITIES: dict[Capability, str] = {
    "history_import_api": "plays",
    "likes_import": "likes",
    "likes_export": "likes_export",
    "playlist_import": "playlist_rules",
}


@pytest.mark.usefixtures("signed_in")
class TestEverySync:
    """What a connector declares is all it takes to sync, everywhere."""

    @pytest.fixture
    def service(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> _FakeService:
        """The registry as it is, with one fake behind every connector."""
        fake = _FakeService()
        registry = {
            name: config
            | {
                "factory": lambda: fake,
                "matching_provider_factory": lambda _: FakeSearch(fake),
                "play_importer_factories": dict.fromkeys(
                    config.get("play_importer_factories", {}), lambda: fake
                ),
            }
            for name, config in discover_connectors().items()
        }

        async def _on_the_session(work, **_):
            return await work(get_unit_of_work(db_session))

        monkeypatch.setattr(discovery, "_connectors_cache", registry)
        monkeypatch.setattr(runner, "execute_use_case", _on_the_session)
        return fake

    def test_every_capability_to_sync_has_one_target(self):
        assert {
            f"{name}:{kind}"
            for name, config in discover_connectors().items()
            for capability, kind in _SYNC_CAPABILITIES.items()
            if capability in config["capabilities"]
        } == set(sync_targets())

    @pytest.mark.parametrize("target", sync_targets())
    async def test_a_target_runs_and_is_shown_everywhere(
        self, target: str, service: _FakeService, db_session: AsyncSession
    ):
        spec = sync_targets()[target]
        if spec.kind == "likes_export":
            await _liked_song(db_session)
        if spec.kind == "playlist_rules":
            service.playlist = evolve(service.playlist, connector_name=spec.service)
            await _playlist_rule(service.playlist, db_session)

        result = await spec.run(TEST_USER_ID)

        assert not result.is_failure
        assert service.asked == [spec.kind]
        assert spec.label != target
        assert touches_for(sync_operation_type(target))
        assert [
            group
            for group in get_args(OperationGroup)
            if sync_operation_type(target) in operation_types_in(group)
        ] == [SYNC_GROUPS[spec.kind]]
        [status] = await get_sync_checkpoint_statuses(TEST_USER_ID, target)
        # The plays checkpoint is the importer's own, and this one is a fake.
        assert status.has_previous_sync is (spec.kind != "plays")


async def _liked_song(session: AsyncSession) -> None:
    uow = get_unit_of_work(session)
    song = await uow.get_track_repository().save_track(make_track())
    await uow.get_preference_repository().set_preferences(
        [TrackPreference(TEST_USER_ID, song.id, "star", "manual", datetime.now(UTC))],
        user_id=TEST_USER_ID,
    )


async def _playlist_rule(playlist: ConnectorPlaylist, session: AsyncSession) -> None:
    uow = get_unit_of_work(session)
    stored = await uow.get_connector_playlist_repository().upsert_model(
        playlist, user_id=TEST_USER_ID
    )
    rule = PlaylistAssignment(
        user_id=TEST_USER_ID,
        connector_playlist_id=stored.id,
        action_type="set_preference",
        action_value="star",
    )
    _ = await uow.get_playlist_assignment_repository().create_assignments(
        [rule], user_id=TEST_USER_ID
    )


class TestOneLedgerRowPerPlay:
    """A play keeps its place in the ledger, whatever imports it and how often."""

    def test_every_declared_mode_has_a_sample_play(self):
        assert SERVICE_PLAYS.keys() == {
            (name, mode)
            for name, config in discover_connectors().items()
            for mode in config.get("play_importer_factories", {})
        }

    @pytest.mark.parametrize(("name", "mode"), SERVICE_PLAYS)
    async def test_a_second_import_adds_no_row(
        self, name: str, mode: str, db_session: AsyncSession, tmp_path: Path
    ):
        sample = SERVICE_PLAYS[name, mode]
        build = discover_connectors()[name]["play_importer_factories"][mode]

        async def ledger() -> list[tuple[str, str]]:
            rows = await db_session.execute(
                text(
                    "SELECT connector_name, connector_track_identifier"
                    " FROM connector_plays"
                )
            )
            return [(row[0], row[1]) for row in rows]

        for _run in range(2):
            await sample.import_once(build(), get_unit_of_work(db_session), tmp_path)
            assert await ledger() == [(name, sample.identifier)]

    @pytest.mark.parametrize(("name", "mode"), SERVICE_PLAYS)
    async def test_an_import_closes_the_connections_that_it_opened(
        self,
        name: str,
        mode: str,
        db_session: AsyncSession,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """The server runs one for each user and schedule, for weeks."""
        opened: list[httpx2.AsyncClient] = []
        make = http_client._make_client

        def record(**options: object) -> httpx2.AsyncClient:
            opened.append(make(**options))
            return opened[-1]

        monkeypatch.setattr(http_client, "_make_client", record)
        importer = discover_connectors()[name]["play_importer_factories"][mode]()

        await SERVICE_PLAYS[name, mode].import_once(
            importer, get_unit_of_work(db_session), tmp_path
        )

        assert [client for client in opened if not client.is_closed] == []


_LIKES: frozenset[Capability] = frozenset({
    "likes_import",
    "likes_export",
    "likes_check",
})
_LONG_AGO = datetime(2019, 5, 1, 12, tzinfo=UTC)


def _declaring(capability: Capability) -> list[str]:
    return [
        name
        for name in _CONNECTORS
        if capability in discover_connectors()[name]["capabilities"]
    ]


def _songs(service: str, *titles: str) -> list[Track]:
    """Library songs that the service has under their title."""
    return [
        make_track(title=title, connector_track_identifiers={service: title})
        for title in titles
    ]


class TestLikes:
    """A like is the same thing on every service that lists, takes or checks it."""

    def test_a_service_with_likes_says_what_they_are_and_has_a_sample(self):
        with_likes = {
            name
            for name, config in discover_connectors().items()
            if config["capabilities"] & _LIKES
        }

        assert with_likes == {
            name for name, config in discover_connectors().items() if "likes" in config
        }
        assert with_likes == set(SERVICE_LIKES)

    def test_the_user_is_told_that_a_heart_also_fills_the_apple_library(self):
        """Nothing else warns them, and mixd can't take the songs out again."""
        note = sync_targets()["apple:likes_export"].note

        assert note is not None
        assert "adds each song to your library" in note
        assert "by hand" in note

    @pytest.mark.parametrize("name", SERVICE_LIKES)
    def test_only_a_like_that_mixd_reads_rates_a_song(self, name: str):
        """One that mixd sent there says nothing new about the user."""
        service = discovery.describe_connector(name)
        assert service.likes is not None

        assert (service.likes.worth is not None) == bool(
            service.capabilities & {"likes_import", "likes_check"}
        )

    @pytest.mark.parametrize("name", _declaring("likes_import"))
    async def test_a_read_gives_each_like_once_with_its_date(self, name: str):
        """A service that doesn't list the newest first may leave out the dates."""
        likes = {f"Song {n}": _LONG_AGO - timedelta(days=n) for n in range(120)}
        connector = SERVICE_LIKES[name](RemoteLikes(likes))

        page = await connector.get_likes()
        read = [*page.songs]
        while page.cursor is not None:
            page = await connector.get_likes(page.cursor)
            read += page.songs

        dates = {like.song.title: like.liked_at for like in read}
        assert [like.song.title for like in read] == [*likes]
        traits = discovery.describe_connector(name).likes
        if traits is not None and traits.newest_first:
            assert dates == likes
        else:
            assert dates in (likes, dict.fromkeys(likes))
        assert {like.song.connector_name for like in read} == {name}

    @pytest.mark.parametrize("name", _declaring("likes_import"))
    async def test_an_account_without_likes_has_one_empty_page(self, name: str):
        page = await SERVICE_LIKES[name](RemoteLikes()).get_likes()

        assert (page.songs, page.cursor, page.total) == ((), None, 0)

    @pytest.mark.parametrize("name", _declaring("likes_import"))
    async def test_a_page_that_cant_be_read_is_not_an_empty_one(self, name: str):
        connector = SERVICE_LIKES[name](RemoteLikes(down=True))

        with pytest.raises(Exception, match=r"."):
            await connector.get_likes()

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_write_answers_for_each_song_in_order(self, name: str):
        remote = RemoteLikes(refuses=frozenset({"Creep"}))
        songs = _songs(name, "Airbag", "Creep", "Lucky")

        results = await SERVICE_LIKES[name](remote).add_likes(songs)

        assert [result.outcome for result in results] == ["liked", "failed", "liked"]
        assert results[1].error
        assert set(remote.liked) == {"Airbag", "Lucky"}

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_like_whose_answer_got_lost_may_be_there(self, name: str):
        """It uses up a place of the limit, so no other song is sent instead."""
        remote = RemoteLikes(refuses=frozenset({"Creep"}), loses=frozenset({"Airbag"}))

        lost, refused = await SERVICE_LIKES[name](remote).add_likes(
            _songs(name, "Airbag", "Creep")
        )

        assert (lost.outcome, lost.may_be_there) == ("failed", True)
        assert (refused.outcome, refused.may_be_there) == ("failed", False)

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_removal_answers_for_each_song_in_order(self, name: str):
        remote = RemoteLikes(
            dict.fromkeys(["Airbag", "Creep", "Lucky", "Kept"], _LONG_AGO),
            refuses=frozenset({"Creep"}),
        )

        results = await SERVICE_LIKES[name](remote).remove_likes([
            LikeToRemove(song, tuple(song.connector_track_identifiers.values()))
            for song in _songs(name, "Airbag", "Creep", "Lucky")
        ])

        assert [r.outcome for r in results] == ["removed", "failed", "removed"]
        assert results[1].error
        assert remote.liked == dict.fromkeys(["Creep", "Kept"], _LONG_AGO)

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_like_goes_from_every_id_of_the_song(self, name: str):
        """One that is left would bring the like back with the next import."""
        ids = ("Airbag", "Airbag (Live)")
        remote = RemoteLikes(dict.fromkeys(ids, _LONG_AGO))
        [song] = _songs(name, "Airbag")
        # Last.fm names a song by its artist and title.
        known = tuple(f"radiohead::{i}" for i in ids) if name == "lastfm" else ids

        [result] = await SERVICE_LIKES[name](remote).remove_likes([
            LikeToRemove(song, known)
        ])

        assert result.outcome == "removed"
        assert remote.liked == {}

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_song_of_which_one_id_fails_has_failed(self, name: str):
        """Its like stays marked, so that the next export takes the rest."""
        ids = ("Airbag", "Creep")
        remote = RemoteLikes(
            dict.fromkeys(ids, _LONG_AGO), refuses=frozenset({"Creep"})
        )
        [song] = _songs(name, "Airbag")
        known = tuple(f"radiohead::{i}" for i in ids) if name == "lastfm" else ids

        [result] = await SERVICE_LIKES[name](remote).remove_likes([
            LikeToRemove(song, known)
        ])

        assert result.outcome == "failed"

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_removal_without_an_answer_has_failed(self, name: str):
        remote = RemoteLikes({"Airbag": _LONG_AGO}, loses=frozenset({"Airbag"}))
        [song] = _songs(name, "Airbag")

        [result] = await SERVICE_LIKES[name](remote).remove_likes([
            LikeToRemove(song, ("Airbag",))
        ])

        assert result.outcome == "failed"
        # It can have worked, and by the second try the user can have liked it again.
        assert remote.writes == ["Airbag"]

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_removal_touches_nothing_but_a_like(self, name: str):
        """Apple has one request that deletes a like and a dislike."""
        remote = RemoteLikes({"Kept": _LONG_AGO}, disliked={"Airbag"})
        [song] = _songs(name, "Airbag")

        [result] = await SERVICE_LIKES[name](remote).remove_likes([
            LikeToRemove(song, ("Airbag",))
        ])

        assert result.outcome == "removed"
        assert remote.disliked == {"Airbag"}
        assert remote.liked == {"Kept": _LONG_AGO}

    @pytest.mark.parametrize("name", _declaring("likes_export"))
    async def test_a_song_that_cant_be_named_there_is_no_failure(self, name: str):
        nameless = make_track(artist="Unknown", connector_track_identifiers={})

        [result] = await SERVICE_LIKES[name](RemoteLikes()).remove_likes([
            LikeToRemove(nameless)
        ])

        assert result.outcome == "unsendable"

    @pytest.mark.parametrize("name", _declaring("likes_check"))
    async def test_a_check_answers_for_the_songs_that_the_service_has(self, name: str):
        liked, not_liked, elsewhere = _songs(name, "Airbag", "Creep", "Lucky")
        elsewhere = evolve(elsewhere, connector_track_identifiers={})
        remote = RemoteLikes({"Airbag": _LONG_AGO, "Lucky": _LONG_AGO})

        answers = await SERVICE_LIKES[name](remote).check_likes([
            liked,
            not_liked,
            elsewhere,
        ])

        assert answers == {liked.id: True, not_liked.id: False}

    @pytest.mark.parametrize("name", _declaring("likes_check"))
    async def test_a_check_that_fails_is_no_answer(self, name: str):
        """A "no" would mark the song as not liked for the rest of the workflow."""
        connector = SERVICE_LIKES[name](RemoteLikes(down=True))

        assert await connector.check_likes(_songs(name, "Airbag")) == {}


_PLAYLISTS: frozenset[Capability] = frozenset({
    "playlist_import",
    "playlist_export",
    "playlist_sync",
})


async def _song_ids(connector: PlaylistReader, playlist_id: str) -> list[str]:
    return (await connector.get_playlist(playlist_id)).track_ids


class TestPlaylists:
    def test_every_service_with_playlists_joins_these_cases(self):
        with_playlists = {
            name
            for name, config in discover_connectors().items()
            if config["capabilities"] & _PLAYLISTS
        }

        assert with_playlists == set(SERVICE_PLAYLISTS)

    @pytest.mark.parametrize("name", _declaring("playlist_import"))
    async def test_a_read_keeps_the_order_the_repeats_and_the_gaps(self, name: str):
        songs = [str(n) for n in range(120)]
        remote = RemotePlaylists({"p1": ["0", UNREADABLE, *songs, "7"]})

        playlist = await SERVICE_PLAYLISTS[name](remote).get_playlist("p1")

        assert playlist.track_ids == ["0", *songs, "7"]
        assert [item.position for item in playlist.items] == [0, *range(2, 123)]
        assert {item.title for item in playlist.items[:2]} == {"Song 0"}
        assert playlist.track_count in (123, None)

    @pytest.mark.parametrize("name", _declaring("playlist_import"))
    async def test_a_file_of_the_users_own_keeps_its_place(self, name: str):
        remote = RemotePlaylists({"p1": ["1", OWN_FILE, "2"]})

        playlist = await SERVICE_PLAYLISTS[name](remote).get_playlist("p1")

        places = {
            item.connector_track_identifier: item.position for item in playlist.items
        }
        assert (places["1"], places["2"]) == (0, 2)

    @pytest.mark.parametrize("name", _declaring("playlist_import"))
    async def test_an_entry_says_as_much_of_a_song_as_a_play(self, name: str):
        """Else a pull stores a poorer copy, and matches it by the names."""
        connector = SERVICE_PLAYLISTS[name](RemotePlaylists({"p1": ["7"]}))

        [item] = (await connector.get_playlist("p1")).items
        song = connector.convert_track_to_connector(item.payload)

        assert song.connector_track_identifier == item.connector_track_identifier == "7"
        assert (song.title, song.isrc) == ("Song 7", RemotePlaylists().isrc("7"))
        assert [credit.credited_name for credit in song.artists] == ["Radiohead"]
        assert (song.album, song.album_identifier) == ("Pablo Honey", "al1")
        assert (song.disc_number, song.track_number) == (1, 7)
        assert song.duration_ms == 200_000

    @pytest.mark.parametrize("name", _declaring("playlist_import"))
    async def test_a_listing_is_not_a_playlist_without_songs(self, name: str):
        remote = RemotePlaylists({"p1": ["1", "2"]}, names={"p1": "Mix"})

        [listed] = await SERVICE_PLAYLISTS[name](remote).fetch_user_playlists()

        assert (listed.connector_playlist_identifier, listed.name) == ("p1", "Mix")
        assert listed.tracks_known is False
        assert listed.track_count in (2, None)

    @pytest.mark.parametrize("name", _declaring("playlist_export"))
    async def test_songs_go_into_a_new_playlist_in_order(self, name: str):
        songs = [str(n % 200) for n in range(250)]
        connector = SERVICE_PLAYLISTS[name](RemotePlaylists())

        made = await connector.create_playlist("Mix", "of the week")
        playlist_id = made.connector_playlist_identifier
        assert await _song_ids(connector, playlist_id) == []
        result = await connector.add_songs(playlist_id, songs)

        assert result == SongsAdded(250)
        assert await _song_ids(connector, playlist_id) == songs

    @pytest.mark.parametrize("name", _declaring("playlist_export"))
    async def test_a_new_playlist_is_private_unless_asked(self, name: str):
        """And says where the user finds it: by a link, or in words."""
        remote = RemotePlaylists()
        config = discover_connectors()[name]

        made = await SERVICE_PLAYLISTS[name](remote).create_playlist("Mix", "")

        assert remote.public == set()
        link = connector_playlist_url(
            name, made.connector_playlist_identifier, made.raw_metadata
        )
        assert (link is None) == ("playlist_without_link" in config)

    @pytest.mark.parametrize(
        "name",
        [n for n, c in discover_connectors().items() if "public_playlist_note" in c],
    )
    async def test_a_public_playlist_has_a_link_when_made_and_when_read(
        self, name: str
    ):
        remote = RemotePlaylists()
        connector = SERVICE_PLAYLISTS[name](remote)

        made = await connector.create_playlist("Mix", "", public=True)

        playlist_id = made.connector_playlist_identifier
        assert remote.public == {playlist_id}
        [listed] = await connector.fetch_user_playlists()
        links = [
            connector_playlist_url(name, playlist_id, playlist.raw_metadata)
            for playlist in (made, listed)
        ]
        assert links[0] is not None
        assert links[0] == links[1]

    @pytest.mark.parametrize("name", _declaring("playlist_export"))
    @pytest.mark.parametrize("fate", ["unanswered", "broken", "garbled"])
    async def test_a_create_without_an_answer_is_sent_once(self, name: str, fate: str):
        remote = RemotePlaylists(**{fate: frozenset({1})})

        with pytest.raises(PlaylistMayExistError, match="The playlist may be there"):
            await SERVICE_PLAYLISTS[name](remote).create_playlist("Mix", "")

        assert len(remote.songs) == 1

    @pytest.mark.parametrize("name", _declaring("playlist_export"))
    @pytest.mark.parametrize(
        ("fate", "reason"),
        [
            ("unanswered", "it gave no answer"),
            ("broken", "it answered with an error (502)"),
        ],
    )
    async def test_an_add_without_an_answer_is_sent_once_and_is_the_last(
        self, name: str, fate: str, reason: str
    ):
        remote = RemotePlaylists({"p1": []}, **{fate: frozenset({2})})
        songs = [str(n) for n in range(350)]

        result = await SERVICE_PLAYLISTS[name](remote).add_songs("p1", songs)

        assert result.error == reason
        assert result.added > 0
        assert result.may_be_there > 0
        # The songs that it says are there, and those that may be.
        assert remote.songs["p1"] == songs[: result.added + result.may_be_there]
        assert remote.writes == ["add", "add"]

    @pytest.mark.parametrize("name", _declaring("playlist_export"))
    async def test_an_add_whose_answer_cant_be_read_may_have_worked(self, name: str):
        """A service whose answer says nothing anyway goes on."""
        remote = RemotePlaylists({"p1": []}, garbled=frozenset({2}))
        songs = [str(n) for n in range(350)]

        result = await SERVICE_PLAYLISTS[name](remote).add_songs("p1", songs)

        assert remote.songs["p1"] == songs[: result.added + result.may_be_there]
        assert (result.error is None) == (result.added == 350)

    @pytest.mark.parametrize("name", _declaring("playlist_export"))
    async def test_a_batch_that_is_refused_stops_the_rest(self, name: str):
        remote = RemotePlaylists({"p1": []}, refused=frozenset({2}))
        songs = [str(n) for n in range(350)]

        result = await SERVICE_PLAYLISTS[name](remote).add_songs("p1", songs)

        assert result.error is not None
        assert result.may_be_there == 0
        assert remote.songs["p1"] == songs[: result.added] != []
        assert remote.writes == ["add", "refused"]

    @pytest.mark.parametrize("name", _declaring("playlist_export"))
    async def test_a_write_that_was_turned_away_goes_out_again(self, name: str):
        remote = RemotePlaylists({"p1": []}, throttled=frozenset({1}))

        result = await SERVICE_PLAYLISTS[name](remote).add_songs("p1", ["1"])

        assert result == SongsAdded(1)
        assert remote.songs["p1"] == ["1"]

    @pytest.mark.parametrize("name", _declaring("playlist_sync"))
    @pytest.mark.parametrize("seed", range(25))
    async def test_edits_end_in_the_target_order(self, name: str, seed: int):
        """With repeats, and with entries that mixd doesn't know."""
        pick = random.Random(seed)
        unknown = (UNREADABLE, OWN_FILE)
        before = pick.choices(["A", "B", "C", "D", "E", *unknown], k=12)
        target = pick.choices("ABCDEFG", k=12)
        remote = RemotePlaylists({"p1": [*before]})

        edits = plan_whole_song_edits(
            [None if s in unknown else _slot(s) for s in before],
            [_slot(song) for song in target],
        )
        outcome = await SERVICE_PLAYLISTS[name](remote).edit_playlist("p1", edits)

        assert (outcome.applied, outcome.error) == (len(edits), None)
        ended = remote.songs["p1"]
        assert [s for s in ended if s not in unknown] == target
        assert [s for s in ended if s in unknown] == [s for s in before if s in unknown]

    @pytest.mark.parametrize("name", _declaring("playlist_sync"))
    async def test_more_removals_than_one_request_takes(self, name: str):
        """Each song has a copy at the other end, so its removals lie far apart."""
        songs = [str(n) for n in range(150)]
        remote = RemotePlaylists({"p1": [*songs, "stays", *songs]})
        edits = plan_whole_song_edits(
            [_slot(song) for song in remote.songs["p1"]], [_slot("stays")]
        )

        outcome = await SERVICE_PLAYLISTS[name](remote).edit_playlist("p1", edits)

        assert (outcome.applied, outcome.error) == (300, None)
        assert remote.songs["p1"] == ["stays"]
        assert remote.writes == ["remove", "remove"]

    @pytest.mark.parametrize("name", _declaring("playlist_sync"))
    @pytest.mark.parametrize("fate", ["unanswered", "broken", "garbled", "refused"])
    async def test_no_edit_follows_one_that_failed(self, name: str, fate: str):
        """The positions of the rest count on it. Sent again, it moves another song."""
        remote = RemotePlaylists({"p1": [*"ABCDE"]}, **{fate: frozenset({2})})
        edits = plan_whole_song_edits(
            [_slot(song) for song in "ABCDE"], [_slot(song) for song in "EDCBA"]
        )

        outcome = await SERVICE_PLAYLISTS[name](remote).edit_playlist("p1", edits)

        assert outcome.applied == 1
        assert outcome.error is not None
        assert len(remote.writes) == 2

    @pytest.mark.parametrize("name", _declaring("playlist_sync"))
    async def test_a_rename_that_fails_says_so_in_words(self, name: str):
        remote = RemotePlaylists({"p1": []}, refused=frozenset({1}))

        with pytest.raises(
            ConnectorSyncError, match=r"it answered with an error \(400"
        ):
            await SERVICE_PLAYLISTS[name](remote).update_playlist_metadata(
                "p1", {"name": "Fresh"}
            )


def _slot(song: str) -> PlaylistSlot:
    return PlaylistSlot(uuid5(NAMESPACE_OID, song), song)


class TestSearch:
    """ "The service doesn't have it" and "it didn't answer" are two things."""

    def test_each_service_that_finds_songs_has_a_sample(self):
        finding = {_package(cls) for cls in _concrete_adapters(BaseMatchingProvider)}

        assert set(SERVICE_SEARCH) == finding

    @pytest.mark.parametrize("name", SERVICE_SEARCH)
    async def test_a_song_that_a_service_does_not_have_was_answered_for(
        self, name: str
    ):
        service = SERVICE_SEARCH[name]
        provider = service.provider(
            lambda _: httpx2.Response(200, json=service.nothing)
        )

        found = await provider.fetch_raw_matches_for_tracks([
            make_track(isrc="GBAYE9200070")
        ])

        assert (found.matches, dict(found.unanswered)) == ({}, {})

    @pytest.mark.parametrize("name", SERVICE_SEARCH)
    @pytest.mark.parametrize("fails", ["first", "every"])
    async def test_a_song_whose_request_failed_was_not_answered_for(
        self, name: str, fails: str
    ):
        """Else mixd would not ask for it again for a day or more."""
        service = SERVICE_SEARCH[name]
        asked: list[httpx2.Request] = []

        def answer(request: httpx2.Request) -> httpx2.Response:
            asked.append(request)
            if fails == "first" and len(asked) > 1:
                return httpx2.Response(200, json=service.nothing)
            return httpx2.Response(service.failure, json={"message": "down"})

        # Last.fm asks by the MBID first.
        song = make_track(isrc="GBAYE9200070").with_connector_metadata(
            "lastfm", {"lastfm_mbid": "8b4e5d3a"}
        )

        found = await service.provider(answer).fetch_raw_matches_for_tracks([song])

        assert found.matches == {}
        assert set(found.unanswered) == {song.id}
        assert found.unanswered[song.id]

    @pytest.mark.parametrize("name", SERVICE_SEARCH)
    async def test_a_service_that_needs_an_isrc_says_so(self, name: str):
        """The number of likes to send leaves out a song without one."""
        service = SERVICE_SEARCH[name]
        asked: list[httpx2.Request] = []

        def answer(request: httpx2.Request) -> httpx2.Response:
            asked.append(request)
            return httpx2.Response(200, json=service.nothing)

        song = make_track(isrc=None)
        found = await service.provider(answer).fetch_raw_matches_for_tracks([song])

        assert discovery.describe_connector(name).needs_isrc is (asked == [])
        assert found.not_asked == ({song.id} if not asked else set())


class TestLookups:
    """What a service says of one of its albums or songs when it is asked by id."""

    def test_each_service_that_answers_has_a_sample(self):
        answering = {
            name
            for name, config in discover_connectors().items()
            if config["capabilities"] & {"album_lookup", "song_lookup"}
        }

        assert set(SERVICE_LOOKUPS) == answering

    @pytest.mark.parametrize("name", SERVICE_LOOKUPS)
    async def test_an_album_states_all_that_a_song_leaves_out(self, name: str):
        service = SERVICE_LOOKUPS[name]
        connector = service.connector(
            lambda _: httpx2.Response(200, json=service.album)
        )

        answers = await connector.get_album_payloads([ALBUM_ID])

        payload = answers.found[ALBUM_ID]
        album = payload.record
        assert (album.connector_name, album.title) == (name, "OK Computer")
        assert (album.format, album.release_date) == ("album", "1997-05-21")
        assert album.barcode == "634904078164"
        assert AlbumCover("https://img/640x640.jpg", 640) in album.covers
        assert album.artists == (ConnectorArtistCredit("Radiohead", "artist-1"),)
        assert payload.positions == (
            TrackPosition(SONG_ID, 1, 1),
            TrackPosition(SECOND_SONG_ID, 1, 2),
        )

    @pytest.mark.parametrize("name", SERVICE_LOOKUPS)
    async def test_a_song_stands_under_the_id_it_was_asked_for_by(self, name: str):
        service = SERVICE_LOOKUPS[name]
        connector = service.connector(lambda _: httpx2.Response(200, json=service.song))

        answers = await connector.get_track_payloads([SONG_ID])

        song = answers.found[SONG_ID]
        assert (song.connector_name, song.connector_track_identifier) == (name, SONG_ID)
        assert song.artists == (ConnectorArtistCredit("Radiohead", "artist-1"),)

    @pytest.mark.parametrize("name", SERVICE_LOOKUPS)
    async def test_a_request_that_fails_is_no_answer(self, name: str):
        connector = SERVICE_LOOKUPS[name].connector(
            lambda _: httpx2.Response(400, json={"message": "down"})
        )

        albums = await connector.get_album_payloads([ALBUM_ID])
        songs = await connector.get_track_payloads([SONG_ID])

        assert (dict(albums.found), albums.unanswered) == ({}, {ALBUM_ID})
        assert (dict(songs.found), songs.unanswered) == ({}, {SONG_ID})


_ACTIONS: list[tuple[PlaybackAction, int | None]] = [
    ("pause", None),
    ("resume", None),
    ("next", None),
    ("previous", None),
    ("seek", 42_000),
]


class TestPlayback:
    """What a service says of the user's player, and what it does with a command."""

    @pytest.fixture(autouse=True)
    def no_pause(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A 429 of one test holds no request of the next one back."""
        monkeypatch.setattr(
            spotify_player, "_limiter", ConnectorRateLimiter(rate_per_second=None)
        )

    def test_each_service_with_a_player_has_a_sample(self):
        assert set(SERVICE_PLAYERS) == set(_declaring("playback"))

    @pytest.mark.parametrize("name", SERVICE_PLAYERS)
    async def test_a_song_that_plays(self, name: str):
        service = SERVICE_PLAYERS[name]

        playback = await service.connector(lambda _: service.song).read_playback()

        assert playback is not None
        assert (playback.is_playing, playback.progress_ms) == (True, 12_000)
        assert (playback.item.kind, playback.item.song_id) == ("song", PLAYING_SONG_ID)
        assert (playback.item.title, playback.item.artists) == (
            "Airbag",
            ("Radiohead",),
        )

    @pytest.mark.parametrize("name", SERVICE_PLAYERS)
    async def test_nothing_that_plays_is_an_answer(self, name: str):
        service = SERVICE_PLAYERS[name]

        assert (
            await service.connector(lambda _: service.nothing).read_playback() is None
        )

    @pytest.mark.parametrize("fate", ["silence", "outage", "turned away"])
    @pytest.mark.parametrize(("action", "position_ms"), _ACTIONS)
    @pytest.mark.parametrize("name", SERVICE_PLAYERS)
    async def test_an_action_without_an_answer_is_sent_once(
        self, name: str, action: PlaybackAction, position_ms: int | None, fate: str
    ):
        """A second "next" would skip two songs, and one that comes late is wrong."""
        turned_away = fate == "turned away"

        def answer(_: httpx2.Request) -> httpx2.Response:
            if fate == "silence":
                raise httpx2.ReadTimeout("no answer")
            return httpx2.Response(429 if turned_away else 503)

        handler, asked = recording(answer)
        connector = SERVICE_PLAYERS[name].connector(handler)

        with pytest.raises(
            RequestTurnedAwayError if turned_away else ServiceUnavailableError
        ):
            await connector.steer_playback(action, position_ms)
        assert len(asked) == 1

    @pytest.mark.parametrize("name", SERVICE_PLAYERS)
    async def test_a_refusal_and_a_missing_device_are_told_apart(self, name: str):
        service = SERVICE_PLAYERS[name]

        with pytest.raises(PlaybackRefusedError):
            await service.connector(lambda _: service.refused).steer_playback("next")
        with pytest.raises(NoActiveDeviceError):
            await service.connector(lambda _: service.no_device).steer_playback("next")
        with pytest.raises(PlaybackRefusedError):
            await service.connector(lambda _: service.refused).read_playback()


class _RecordingStorage:
    """Holds no token; remembers which services were asked for."""

    def __init__(self) -> None:
        self.asked: set[str] = set()

    async def load_token(self, service: str, user_id: str) -> None:
        self.asked.add(service)


def _concrete_adapters[T](base: type[T]) -> list[type[T]]:
    """Every adapter of a connector package that extends ``base``."""
    found: list[type[T]] = []
    for cls in base.__subclasses__():
        if inspect.isabstract(cls) or "._shared." in cls.__module__:
            found += _concrete_adapters(cls)
        elif cls.__module__.startswith("src.infrastructure.connectors."):
            found.append(cls)
    return found


def _package(cls: type) -> str:
    return cls.__module__.split(".")[3]


class TestOneNamePerConnector:
    """The registry key is the only name that a connector has."""

    async def test_status_and_stored_token_use_the_registry_key(self):
        for name, config in discover_connectors().items():
            storage = _RecordingStorage()

            status = await get_connector_status(name, config, "test-user", storage)

            assert status.name == name
            assert storage.asked <= {name}, name

    async def test_importers_and_resolvers_are_found_under_the_registry_key(self):
        plays = PlayImportServiceRegistry()
        for name, config in discover_connectors().items():
            for kind in config.get("play_importer_factories", {}):
                importer = await plays.create_play_importer(name, kind, make_mock_uow())
                resolver = await plays.create_play_resolver(name)
                assert {_package(type(importer)), _package(type(resolver))} == {name}

    def test_a_connector_that_wants_its_own_ids_can_find_them(self):
        """Enrichment, and a like that goes by id, need what the provider finds."""
        for name, config in discover_connectors().items():
            if "matching_provider_factory" in config:
                provider = config["matching_provider_factory"](config["factory"]())
                assert provider.service_name == name
            else:
                assert "track_enrichment" not in config["capabilities"], name
                likes = config.get("likes")
                assert likes is None or not likes.by_id, name

    def test_matching_and_resolving_adapters_name_their_package(self):
        providers = {
            _package(cls): cls.__new__(cls).service_name
            for cls in _concrete_adapters(BaseMatchingProvider)
        }
        resolvers = {
            _package(cls): cls.__new__(cls).connector_name
            for cls in _concrete_adapters(InwardTrackResolver)
        }

        assert {"apple", "lastfm", "musicbrainz", "spotify", "tidal"} == set(providers)
        assert {"apple", "lastfm", "spotify", "tidal"} == set(resolvers)
        assert all(package == name for package, name in providers.items())
        assert all(package == name for package, name in resolvers.items())


# ── One answer to "does this connection work?" ───────────────────────────────

_HOUR = 3600
_LIVE = {"access_token": "at", "refresh_token": "rt"}

# What is stored → the verdict on the sign-in as such.
_SIGN_INS: dict[str, tuple[StoredToken | None, ConnectionState]] = {
    "none": (None, "not_connected"),
    "fresh": (StoredToken(**_LIVE, expires_at=int(time.time()) + _HOUR), "usable"),
    "expired, renewable": (StoredToken(**_LIVE, expires_at=1), "usable"),
    "expired": (StoredToken(access_token="at", expires_at=1), "reconnect"),
    "without an end": (StoredToken(session_key="sk"), "usable"),
    "refused": (
        StoredToken(account_name="ash", extra_data={"reauth_required": True}),
        "reconnect",
    ),
}
_CARDS = {
    "not_connected": "disconnected",
    "reconnect": "needs_reauth",
    "usable": "connected",
}


class TestOneAnswerPerConnection:
    """The card, the check before a sync and the poller agree for every service."""

    @pytest.fixture
    def stored(self, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
        """The user's sign-in; the server itself has no account of its own."""
        monkeypatch.setattr(settings, "credentials", CredentialsConfig())
        storage = AsyncMock()
        monkeypatch.setattr(connections, "get_token_storage", lambda: storage)
        return storage.load_token

    @pytest.mark.parametrize("sign_in", _SIGN_INS)
    @pytest.mark.parametrize("name", _WITH_SIGN_IN)
    async def test_card_check_and_poller_agree(
        self,
        stored: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        sign_in: str,
    ):
        config = discover_connectors()[name]
        token, verdict = _SIGN_INS[sign_in]
        rules = connections.sign_in_rules(name)
        every_scope = frozenset().union(*rules.scopes.values())
        stored.return_value = token and {**token, "scope": " ".join(every_scope)}
        # A refresh asks the service, and only marks what is stored here.
        without_request = {**config, "sign_in": evolve(rules, refresh=None)}
        monkeypatch.setattr(discovery, "_connectors_cache", {name: without_request})

        card = await get_connector_status(
            name, without_request, "u1", AsyncMock(load_token=stored)
        )

        assert card.state == _CARDS[verdict]
        for capability in [None, *config["capabilities"]]:
            poller = await connections.StoredConnections().connection(
                name, "u1", capability
            )
            assert poller.state == verdict
            if verdict == "usable":
                await connections.require_connection(name, "u1", capability)
                continue
            with pytest.raises(ConnectorAuthRequiredError) as refused:
                await connections.require_connection(name, "u1", capability)
            assert (refused.value.service, refused.value.reason) == (name, verdict)

    async def test_a_missing_permission_stops_only_its_feature(self, stored: AsyncMock):
        for name in _WITH_SIGN_IN:
            stored.return_value = StoredToken(access_token="at", scope="")
            needed = connections.sign_in_rules(name).scopes

            assert (await connections.load_connection(name, "u1")).state == "usable"
            for capability in discover_connectors()[name]["capabilities"]:
                verdict = await connections.load_connection(name, "u1", capability)
                assert verdict.missing_scopes == needed.get(capability, frozenset())
                assert verdict.usable == (capability not in needed)

    async def test_the_card_knows_that_a_permission_is_missing(
        self, stored: AsyncMock, monkeypatch: pytest.MonkeyPatch
    ):
        """It is the place where the user gives it, so it says so."""
        for name in _WITH_SIGN_IN:
            rules = connections.sign_in_rules(name)
            config = {
                **discover_connectors()[name],
                "sign_in": evolve(rules, refresh=None),
            }
            stored.return_value = StoredToken(access_token="at", scope="")

            card = await get_connector_status(
                name, config, "u1", AsyncMock(load_token=stored)
            )

            assert card.state == "connected"
            assert card.permission_missing is bool(rules.scopes)

    async def test_a_sign_in_that_ended_unseen_is_refused_before_a_sync(
        self, stored: AsyncMock, monkeypatch: pytest.MonkeyPatch
    ):
        """What is stored still looks usable until somebody asks the service."""
        stored.return_value = StoredToken(**_LIVE, expires_at=1)

        async def _refused(user_id: str, storage: object) -> None:
            stored.return_value = _SIGN_INS["refused"][0]

        rules = SignInRules(refresh=_refused)
        monkeypatch.setattr(connections, "sign_in_rules", lambda _: rules)

        with pytest.raises(ConnectorAuthRequiredError) as refusal:
            await connections.require_connection("spotify", "u1", "likes_import")
        assert refusal.value.reason == "reconnect"

    async def test_the_end_of_a_spotify_sign_in_is_known(self, stored: AsyncMock):
        """180 days after the user signed in; a refresh does not extend it."""
        stored.return_value = StoredToken(
            **_LIVE,
            expires_at=1_700_003_600,
            extra_data={"authorized_at": 1_700_000_000},
        )

        verdict = await connections.load_connection("spotify", "u1")

        assert verdict.ends_at == 1_715_552_000

    @pytest.mark.parametrize(
        ("user_id", "state"), [("default", "usable"), ("u1", "not_connected")]
    )
    async def test_the_servers_own_lastfm_account_is_the_local_users_only(
        self,
        stored: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
        user_id: str,
        state: str,
    ):
        monkeypatch.setattr(
            settings,
            "credentials",
            CredentialsConfig(
                lastfm_key="k", lastfm_username="owner", lastfm_password="p"
            ),
        )
        stored.return_value = None

        assert (await connections.load_connection("lastfm", user_id)).state == state


# ── A service's songs become library tracks ──────────────────────────────────

_ISRC_ONLY = ["tidal"]
_NAMES_DECIDE = sorted(SERVICE_SONGS.keys() - _ISRC_ONLY)


async def _play(
    session: AsyncSession, service: str, *songs: Song, asked: Sequence[str] = ()
) -> tuple[dict[str, Track], AsyncMock]:
    """Resolve plays of ``songs``, and of the ``asked`` ids that nobody knows."""
    resolver, lookup = SERVICE_SONGS[service].resolver(songs)
    tracks, _ = await resolver.resolve_to_canonical_tracks(
        [*(song.id for song in songs), *asked],
        get_unit_of_work(session),
        user_id=TEST_USER_ID,
    )
    return tracks, lookup


async def _save_owner(session: AsyncSession, *, seconds: int) -> Track:
    """A library track that already holds the song's ISRC."""
    return (
        await get_unit_of_work(session)
        .get_track_repository()
        .save_track(
            make_track(
                title="Creep",
                artist="Radiohead",
                duration_ms=seconds * 1000,
                isrc="GBAYE9200070",
                connector_track_identifiers={},
            )
        )
    )


async def _stored_song(session: AsyncSession, track_id: UUID) -> dict[str, object]:
    """What the library knows about a track, with each artist's id at the service."""
    song = (
        await session.execute(
            text(
                "SELECT t.title, t.album, t.duration_ms, t.isrc, t.release_date,"
                " a.title AS album_record, t.artists_text"
                " FROM tracks t LEFT JOIN albums a ON a.id = t.album_id"
                " WHERE t.id = :id"
            ),
            {"id": track_id},
        )
    ).one()
    credits = await session.execute(
        text(
            "SELECT c.credited_name, s.connector_artist_identifier"
            " FROM track_artists c"
            " LEFT JOIN artist_mappings m ON m.artist_id = c.artist_id"
            " LEFT JOIN connector_artists s ON s.id = m.connector_artist_id"
            " WHERE c.track_id = :id ORDER BY c.position"
        ),
        {"id": track_id},
    )
    return {**song._mapping, "credits": [tuple(row) for row in credits]}


class TestOneSongPerService:
    """A song is the same song, whether it was played or liked."""

    def test_every_service_that_resolves_its_ids_has_a_sample_song(self):
        """A new service joins these cases with one entry in the samples."""
        resolving = {_package(cls) for cls in _concrete_adapters(WritePlanningResolver)}

        assert set(SERVICE_SONGS) == resolving

    @pytest.mark.parametrize("service", SERVICE_SONGS)
    async def test_a_play_and_a_like_give_the_same_song(
        self, db_session: AsyncSession, service: str
    ):
        played, _ = await _play(db_session, service, Song())
        of_the_play = await _stored_song(db_session, played["song-1"].id)

        async with acting_as(db_session, "other-user"):
            [liked] = await TrackResolutionService().ingest(
                service,
                [SERVICE_SONGS[service].record(Song())],
                get_unit_of_work(db_session),
                user_id="other-user",
            )
            of_the_like = await _stored_song(db_session, liked.id)

        artist_id = {"apple": "artist-1", "spotify": "artist-1", "tidal": "artist-0"}
        released = {"spotify": datetime(1993, 2, 22, tzinfo=UTC)}
        assert of_the_play == of_the_like
        assert of_the_play == {
            "title": "Creep",
            "artists_text": "Radiohead",
            "credits": [("Radiohead", artist_id[service])],
            "album": "Pablo Honey",
            "album_record": "Pablo Honey",
            "duration_ms": 239_000,
            "release_date": released.get(service),
            "isrc": "GBAYE9200070",
        }

    @pytest.mark.parametrize("service", SERVICE_SONGS)
    async def test_the_holder_of_the_isrc_is_reused(
        self, db_session: AsyncSession, service: str
    ):
        owner = await _save_owner(db_session, seconds=239)

        tracks, _ = await _play(db_session, service, Song())

        assert tracks["song-1"].id == owner.id
        [(method, primary)] = await db_session.execute(
            text("SELECT match_method, is_primary FROM track_mappings")
        )
        assert (method, primary) == ("isrc_match", True)

    @pytest.mark.parametrize("service", SERVICE_SONGS)
    async def test_a_holder_of_another_length_is_reviewed(
        self, db_session: AsyncSession, service: str
    ):
        """The new track doesn't claim the ISRC until a person decides."""
        owner = await _save_owner(db_session, seconds=179)

        tracks, _ = await _play(db_session, service, Song())

        assert tracks["song-1"].id != owner.id
        assert tracks["song-1"].isrc is None
        [(track_id, method)] = await db_session.execute(
            text("SELECT track_id, match_method FROM match_reviews")
        )
        assert (track_id, method) == (owner.id, "isrc_suspect")

    @pytest.mark.parametrize("service", _NAMES_DECIDE)
    @pytest.mark.parametrize("isrc", [None, "GBAYE9300009"])
    async def test_a_song_of_the_same_name_artist_and_length_is_reused(
        self, db_session: AsyncSession, service: str, isrc: str | None
    ):
        owner = await _save_owner(db_session, seconds=239)

        tracks, _ = await _play(db_session, service, Song(isrc=isrc))

        assert tracks["song-1"].id == owner.id

    @pytest.mark.parametrize("service", _NAMES_DECIDE)
    @pytest.mark.parametrize("isrc", [None, "GBAYE9300009"])
    @pytest.mark.parametrize(
        "other",
        [
            {"title": "Lurgee"},
            {"artist": "Another Band"},
            # A live version: the same name, two minutes longer.
            {"seconds": 359},
        ],
        ids=["title", "artist", "length"],
    )
    async def test_a_song_that_differs_becomes_one_of_its_own(
        self,
        db_session: AsyncSession,
        service: str,
        isrc: str | None,
        other: dict,
    ):
        owner = await _save_owner(db_session, seconds=239)

        tracks, _ = await _play(db_session, service, Song(isrc=isrc, **other))

        assert tracks["song-1"].id != owner.id
        assert tracks["song-1"].isrc == isrc

    @pytest.mark.parametrize("service", _ISRC_ONLY)
    async def test_a_song_without_an_isrc_is_not_stored_and_not_asked_again(
        self, db_session: AsyncSession, service: str
    ):
        tracks, lookup = await _play(db_session, service, Song(isrc=None))
        again, second_lookup = await _play(db_session, service, Song(isrc=None))

        assert tracks == again == {}
        lookup.assert_awaited()
        second_lookup.assert_not_awaited()

    @pytest.mark.parametrize("service", SERVICE_SONGS)
    async def test_an_id_that_the_service_does_not_know_is_not_asked_again(
        self, db_session: AsyncSession, service: str
    ):
        tracks, lookup = await _play(db_session, service, asked=["gone"])
        again, second_lookup = await _play(db_session, service, asked=["gone"])

        assert tracks == again == {}
        lookup.assert_awaited()
        second_lookup.assert_not_awaited()
