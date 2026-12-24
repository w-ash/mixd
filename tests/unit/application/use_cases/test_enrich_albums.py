"""Unit tests for the album-enrichment operation.

What the operation decides: how an album is identified and at what cost, what
a window fills in from Spotify, and what a fault or a tie leaves behind. The
loop itself is covered through the artist recipe in ``test_enrich_artists.py``.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import groupby
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid7

from attrs import evolve
import pytest

from src.application.connector_protocols import AlbumPayloadConnector
from src.application.use_cases.enrich_albums import (
    EnrichAlbumsCommand,
    EnrichAlbumsUseCase,
)
from src.domain.entities.album import Album, ConnectorAlbum
from src.domain.entities.operations import OperationResult
from src.domain.entities.track import ArtistCredit, ConnectorArtistCredit
from src.domain.exceptions import ServiceUnavailableError, SpotifyQuotaExhaustedError
from src.domain.matching.album_enrichment import (
    AlbumPayload,
    AlbumPayloads,
    Release,
    ReleaseGroup,
    TrackPosition,
)
from src.domain.matching.album_resolution import NamedTracks, ShelvedAlbum
from src.domain.repositories.album import AlbumEdition
from src.domain.repositories.mapping import MappingAssertion
from tests.fixtures import TEST_USER_ID, make_mock_uow
from tests.fixtures.mocks import (
    make_mock_album_enrichment_provider,
    make_mock_album_placement_repo,
    make_mock_album_repo,
    make_mock_connector_record_repo,
    make_mock_connector_repo,
    record_calls,
)


def _album(title: str = "Swim", artist: str | None = "Caribou", **fields) -> Album:
    return Album(
        title=title,
        user_id=TEST_USER_ID,
        artists=(ArtistCredit(credited_name=artist),) if artist else (),
        is_various=artist is None,
        **fields,
    )


def _group(mbid: str = "rg-swim", title: str = "Swim", **fields) -> ReleaseGroup:
    return ReleaseGroup(**{
        "mbid": mbid,
        "title": title,
        "primary_credit": "Caribou",
        "album_type": "album",
        "secondary_types": frozenset(),
        "first_release_date": None,
        **fields,
    })


def _edition(
    connector: str, identifier: str, title: str = "Swim", *, tracks: int = 2, **mapping
) -> AlbumEdition:
    return AlbumEdition(
        ConnectorAlbum(connector, identifier, title, artists=()), tracks, **mapping
    )


def _payload(identifier: str, *tracks: str) -> AlbumPayload:
    return AlbumPayload(
        record=ConnectorAlbum("spotify", identifier, "Swim", artists=()),
        positions=tuple(
            TrackPosition(track, 1, number) for number, track in enumerate(tracks, 1)
        ),
    )


def _records_repo(**overrides) -> MagicMock:
    """A connector-album cache that stores what it is given."""
    repo = make_mock_connector_record_repo(**overrides)

    async def _echo(
        _connector: str, records: Sequence[ConnectorAlbum]
    ) -> dict[str, ConnectorAlbum]:
        return {record.connector_album_identifier: record for record in records}

    repo.upsert_records.side_effect = _echo
    repo.ensure_records.side_effect = _echo
    return repo


class _Run:
    """One run over ``albums``, wired to fakes a test can read back."""

    def __init__(
        self,
        *albums: Album,
        editions: Mapping[UUID, list[AlbumEdition]] | None = None,
        spotify: AlbumPayloads | Exception | None = None,
        records: MagicMock | None = None,
        **provider: object,
    ) -> None:
        self.provider = make_mock_album_enrichment_provider(**provider)
        self.albums = make_mock_album_repo(
            list_needing_enrichment=list(albums), find_editions=editions or {}
        )
        self.placement = make_mock_album_placement_repo()
        self.records = records or _records_repo()
        self.tracks = make_mock_connector_repo(store_album_payloads=2)
        self.spotify = AsyncMock(spec=AlbumPayloadConnector)
        if isinstance(spotify, Exception):
            self.spotify.get_album_payloads.side_effect = spotify
        else:
            self.spotify.get_album_payloads.return_value = spotify or AlbumPayloads()
        self.uow = make_mock_uow(
            album_repo=self.albums,
            album_placement_repo=self.placement,
            album_connector_repo=self.records,
            album_enrichment_provider=self.provider,
            connector_repo=self.tracks,
        )
        connectors = self.uow.get_service_connector_provider.return_value
        connectors.get_connector.return_value = self.spotify

    async def __call__(self, **command: object) -> OperationResult:
        result = await EnrichAlbumsUseCase().execute(
            EnrichAlbumsCommand(user_id=TEST_USER_ID, **command), self.uow
        )
        return result.result

    @property
    def identities(self) -> list[tuple[UUID, str]]:
        return [
            (identity.album_id, identity.release_group_mbid)
            for call in self.albums.set_identity.await_args_list
            for identity in call.args[0]
        ]

    @property
    def enriched(self) -> list[UUID]:
        return [
            album_id
            for call in self.albums.mark_enriched.await_args_list
            if "at" not in call.kwargs
            for album_id in call.args[0]
        ]

    @property
    def retried(self) -> list[tuple[UUID, datetime]]:
        """The albums marked as of an earlier time, and that time."""
        return [
            (album_id, call.kwargs["at"])
            for call in self.albums.mark_enriched.await_args_list
            if "at" in call.kwargs
            for album_id in call.args[0]
        ]


class TestIdentification:
    async def test_the_release_its_tracks_are_on_states_the_group(self):
        album = _album()
        release = Release(
            "rel-1", "Swim", "720642442524", _group(edition_titles=("Swim",))
        )
        run = _Run(
            album,
            editions={album.id: [_edition("musicbrainz", "rel-1")]},
            lookup_release=release,
            lookup_release_group=_group(urls=("https://www.discogs.com/master/1",)),
        )

        result = await run()

        run.provider.lookup_release.assert_awaited_once_with("rel-1")
        run.provider.search_release_groups.assert_not_awaited()
        assert run.identities == [(album.id, "rg-swim")]
        ((claim,),) = run.records.claim_mappings.await_args.args
        assert claim["album_id"] == album.id
        assert claim["match_method"] == "mbid"
        assert claim["confidence_evidence"]["level"] == "release_group"
        ((_, (group,)),) = (c.args for c in run.records.upsert_records.await_args_list)
        # A release names its group here, and a group names itself.
        assert group.family_identifier == group.connector_album_identifier == "rg-swim"
        assert group.raw_metadata["urls"] == ["https://www.discogs.com/master/1"]
        ((_, (edition,)),) = (
            c.args for c in run.records.ensure_records.await_args_list
        )
        assert (edition.family_identifier, edition.barcode) == (
            "rg-swim",
            "720642442524",
        )
        assert result.summary_metrics.get("resolved") == 1

    async def test_a_release_of_another_title_costs_no_request(self):
        """The stored release of a recording can be a compilation it is on."""
        album = _album("Swim (Deluxe Edition) - EP")
        ep = _group(album_type="ep")
        run = _Run(
            album,
            editions={album.id: [_edition("musicbrainz", "rel-now", "Now 38")]},
            search_release_groups=[ep],
            lookup_release_group=ep,
        )

        _ = await run()

        run.provider.lookup_release.assert_not_awaited()
        run.provider.search_release_groups.assert_awaited_once_with("Swim", "Caribou")
        assert run.identities == [(album.id, "rg-swim")]
        ((claim,),) = run.records.claim_mappings.await_args.args
        assert claim["confidence_evidence"]["level"] == "stripped_title"

    async def test_one_tracks_release_does_not_tell_an_album_from_its_single(self):
        """The title track is on both, and either can be the stored release."""
        album = _album()
        run = _Run(
            album,
            editions={album.id: [_edition("musicbrainz", "rel-single", tracks=1)]},
            lookup_release=Release(
                "rel-single", "Swim", None, _group("rg-single", album_type="single")
            ),
            search_release_groups=[_group("rg-album"), _group("rg-single")],
        )

        result = await run()

        assert run.identities == []
        assert result.summary_metrics.get("ambiguous") == 1

    async def test_a_release_by_someone_else_falls_back_to_the_search(self):
        album = _album()
        run = _Run(
            album,
            editions={album.id: [_edition("musicbrainz", "rel-1")]},
            lookup_release=Release(
                "rel-1", "Swim", None, _group("rg-other", primary_credit="Nobody")
            ),
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )

        _ = await run()

        assert run.identities == [(album.id, "rg-swim")]

    async def test_a_tie_identifies_nothing_and_is_counted(self):
        album = _album()
        run = _Run(
            album,
            search_release_groups=[_group("rg-album"), _group("rg-single")],
        )

        result = await run()

        assert run.identities == []
        assert run.enriched == [album.id]
        assert result.summary_metrics.get("ambiguous") == 1
        assert result.summary_metrics.get("unresolved") == 1

    async def test_an_album_with_no_single_artist_is_never_searched(self):
        album = _album("Greatest Hits", None)
        run = _Run(album)

        result = await run()

        run.provider.search_release_groups.assert_not_awaited()
        assert result.summary_metrics.get("unresolved") == 1
        assert run.enriched == [album.id]

    async def test_two_albums_on_one_group_are_both_identified_and_one_maps_it(self):
        first, second = _album(), _album("Swim (Deluxe Edition)")
        records = _records_repo()
        run = _Run(
            first,
            second,
            records=records,
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )

        async def _first_holds(rows: Sequence[Mapping[str, object]]):
            record_id = rows[0]["connector_album_id"]
            records.find_owners_by_record_ids.return_value = {record_id: first}
            return MappingAssertion(created=(uuid7(),), held={record_id: first.id})

        records.claim_mappings.side_effect = _first_holds

        result = await run()

        assert run.identities == [(first.id, "rg-swim"), (second.id, "rg-swim")]
        assert result.summary_metrics.get("shared_mbid") == 1
        # Two editions of one work are routine, so the run is a clean one.
        assert not result.is_failure

    async def test_a_group_no_lookup_stated_leaves_the_stored_pages_alone(self):
        run = _Run(
            _album(), search_release_groups=[_group()], lookup_release_group=None
        )

        _ = await run()

        ((_, (group,)),) = (c.args for c in run.records.upsert_records.await_args_list)
        # The write lays its keys over the stored ones.
        assert "urls" not in group.raw_metadata


_A_MINUTE = timedelta(minutes=1)
_OUTAGE = ServiceUnavailableError("MusicBrainz did not answer: HTTP 503")


class TestQueue:
    """Which albums a run marks enriched, and which are due again sooner."""

    async def test_an_outage_makes_an_album_due_again_in_a_day(self):
        lost, found = _album("Lost"), _album()
        run = _Run(lost, found, lookup_release_group=_group())

        async def _search(title: str, _artist: str) -> list[ReleaseGroup]:
            if title == "Lost":
                raise _OUTAGE
            return [_group()]

        run.provider.search_release_groups.side_effect = _search
        before = datetime.now(UTC)

        result = await run(refresh_older_than_days=7)

        assert run.enriched == [found.id]
        (mark,) = run.retried
        assert mark[0] == lost.id
        # A run looks at what is older than 7 days, and in a day this one is.
        assert timedelta() <= mark[1] - (before - timedelta(days=6)) < _A_MINUTE
        (issue,) = result.resolution_failures
        assert issue["album"] == "Lost"
        assert "MusicBrainz did not answer" in str(issue["reason"])

    async def test_a_retry_mark_is_never_in_the_future(self):
        """A run that takes every album, however fresh, has a cutoff of now."""
        run = _Run(_album())
        run.provider.search_release_groups.side_effect = _OUTAGE

        _ = await run(refresh_older_than_days=0)

        ((_, mark),) = run.retried
        assert mark <= datetime.now(UTC)

    @pytest.mark.parametrize("call", ["lookup_release", "lookup_release_group"])
    async def test_an_outage_midway_through_an_album_is_an_outage_too(self, call: str):
        album = _album()
        run = _Run(
            album,
            editions={album.id: [_edition("musicbrainz", "rel-1")]},
            lookup_release=Release("rel-1", "Swim", None, _group()),
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )
        getattr(run.provider, call).side_effect = _OUTAGE

        _ = await run()

        assert (run.enriched, run.identities) == ([], [])
        assert [album_id for album_id, _ in run.retried] == [album.id]

    async def test_a_fault_of_one_album_does_not_hold_its_place_in_the_queue(self):
        album = _album()
        run = _Run(album)
        run.provider.search_release_groups.side_effect = ValueError("bad response")

        result = await run()

        assert run.enriched == [album.id]
        assert result.is_failure

    @pytest.mark.parametrize(
        "spotify",
        [
            SpotifyQuotaExhaustedError(),
            RuntimeError("no such connector"),
            AlbumPayloads(unanswered=frozenset({"al-1"})),
        ],
        ids=["quota", "fault", "unanswered"],
    )
    async def test_an_album_spotify_did_not_answer_for_is_due_again_in_a_day(
        self, spotify: AlbumPayloads | Exception
    ):
        unfilled, not_on_spotify = _album(), _album("Up in Flames")
        run = _Run(
            unfilled,
            not_on_spotify,
            editions={unfilled.id: [_edition("spotify", "al-1")]},
            spotify=spotify,
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )

        _ = await run()

        # What MusicBrainz said is kept.
        assert run.identities == [(unfilled.id, "rg-swim")]
        assert run.enriched == [not_on_spotify.id]
        assert [album_id for album_id, _ in run.retried] == [unfilled.id]

    async def test_an_album_that_is_never_searched_does_not_hide_an_outage(self):
        albums = [_album("Greatest Hits", None), *(_album() for _ in range(500))]
        run = _Run(*albums)
        run.albums.list_needing_enrichment.side_effect = [albums[:500], albums[500:]]
        run.provider.search_release_groups.side_effect = ServiceUnavailableError

        result = await run()

        assert result.summary_metrics.get("albums_processed") == 500
        assert "stopped early" in str(result.resolution_failures[0]["reason"])

    async def test_each_window_fills_one_spotify_call(self):
        albums = [_album(f"Album {number}") for number in range(40)]
        run = _Run(
            *albums,
            editions={
                album.id: [_edition("spotify", f"al-{number}")]
                for number, album in enumerate(albums)
            },
        )

        _ = await run()

        assert [
            len(call.args[0]) for call in run.spotify.get_album_payloads.await_args_list
        ] == [20, 20]


class Deadlock(Exception):
    sqlstate = "40P01"


class TestWindowWrite:
    """One window's write: the lock order, and what a failure costs."""

    def _run(self, *albums: Album) -> _Run:
        run = _Run(
            *albums,
            editions={album.id: [_edition("spotify", "al-1")] for album in albums},
            spotify=AlbumPayloads(found={"al-1": _payload("al-1", "t1", "t2")}),
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )
        run.records.claim_mappings.return_value = MappingAssertion(created=(uuid7(),))
        return run

    async def test_the_whole_window_is_locked_before_an_album_changes(self):
        found, unknown = _album(), _album("Unknown")
        run = self._run(found, unknown)
        timeline: list[str] = []
        record_calls(timeline, "lock", run.albums.lock)
        record_calls(
            timeline, "write", run.albums.set_identity, run.albums.mark_enriched
        )

        _ = await run()

        run.albums.lock.assert_awaited_once_with(
            [found.id, unknown.id], user_id=TEST_USER_ID
        )
        assert timeline == ["lock", "write", "write"]

    async def test_a_window_that_fails_is_reported_and_the_run_goes_on(self):
        albums = [_album() for _ in range(21)]
        run = self._run(*albums)
        run.records.claim_mappings.side_effect = [
            ValueError("bad row"),
            MappingAssertion(created=(uuid7(),)),
        ]

        result = await run()

        # Placing the tracks on no album, each window, and the lost one's mark.
        assert run.uow.savepoint.call_count == 4
        # The failed window was rolled back, so only the last album counts.
        assert result.summary_metrics.get("resolved") == 1
        assert result.summary_metrics.get("tracks_placed") == 2
        assert result.summary_metrics.get("mappings_seeded") == 1
        (issue,) = result.resolution_failures
        assert issue == {
            "album": "20 albums",
            "reason": "not written: ValueError: bad row",
        }
        # Marked again after the rollback took the first mark away.
        window = [album.id for album in albums[:20]]
        assert run.enriched == [*window, *window, albums[20].id]
        # Placing the tracks on no album, the candidate read, and each window.
        assert run.uow.commit_batch.await_count == 4

    async def test_contention_is_tried_once_more_and_counted_once(self):
        run = self._run(_album())
        run.records.claim_mappings.side_effect = [
            Deadlock,
            MappingAssertion(created=(uuid7(),)),
        ]

        result = await run()

        assert not result.is_failure
        assert result.summary_metrics.get("resolved") == 1
        assert result.summary_metrics.get("tracks_placed") == 2

    async def test_contention_that_lasts_costs_the_window_not_the_run(self):
        run = self._run(_album())
        run.records.claim_mappings.side_effect = Deadlock

        result = await run()

        assert run.records.claim_mappings.await_count == 2
        (issue,) = result.resolution_failures
        assert "Deadlock" in str(issue["reason"])
        # Marked only by the writes that were rolled back, so they stay due.
        assert run.albums.mark_enriched.await_count == 2

    async def test_a_mark_that_fails_too_does_not_end_the_run(self):
        albums = [_album() for _ in range(21)]
        run = self._run(*albums)
        run.albums.mark_enriched.side_effect = [ValueError, ValueError, None]

        result = await run()

        assert result.summary_metrics.get("albums_processed") == 21
        assert result.summary_metrics.get("resolved") == 1


class TestSpotifyFill:
    async def test_an_unidentified_album_is_filled_too(self):
        album = _album()
        payload = _payload("al-1", "t1", "t2")
        run = _Run(
            album,
            editions={album.id: [_edition("spotify", "al-1")]},
            spotify=AlbumPayloads(found={"al-1": payload}),
        )

        result = await run()

        assert run.identities == []
        run.spotify.get_album_payloads.assert_awaited_once_with(["al-1"])
        run.tracks.store_album_payloads.assert_awaited_once_with("spotify", [payload])
        run.albums.link_credit_artists.assert_awaited_once_with(
            [album.id], user_id=TEST_USER_ID
        )
        assert result.summary_metrics.get("editions_read") == 1
        assert result.summary_metrics.get("tracks_placed") == 2

    async def test_every_provider_answers_before_the_windows_first_write(self):
        album = _album()
        run = _Run(
            album,
            editions={album.id: [_edition("spotify", "al-1")]},
            spotify=AlbumPayloads(found={"al-1": _payload("al-1", "t1")}),
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )
        timeline: list[str] = []

        record_calls(
            timeline,
            "provider",
            run.provider.search_release_groups,
            run.provider.lookup_release_group,
            run.spotify.get_album_payloads,
        )
        record_calls(
            timeline,
            "write",
            run.records.upsert_records,
            run.records.claim_mappings,
            run.tracks.store_album_payloads,
            run.albums.set_identity,
            run.albums.link_credit_artists,
        )
        record_calls(timeline, "commit", run.uow.commit_batch)

        _ = await run()

        assert [event for event, _ in groupby(timeline)] == [
            "commit",
            "provider",
            "write",
            "commit",
        ]

    @pytest.mark.parametrize(
        ("spotify", "reason"),
        [
            (RuntimeError("not connected"), "not connected"),
            (AlbumPayloads(unanswered=frozenset({"al-1"})), "1 album(s)"),
        ],
        ids=["fault", "unanswered"],
    )
    async def test_a_spotify_fault_is_an_issue_and_keeps_the_identities(
        self, spotify: AlbumPayloads | Exception, reason: str
    ):
        album = _album()
        run = _Run(
            album,
            editions={album.id: [_edition("spotify", "al-1")]},
            spotify=spotify,
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )

        result = await run()

        assert run.identities == [(album.id, "rg-swim")]
        (issue,) = result.resolution_failures
        assert reason in str(issue["reason"])

    async def test_a_faulty_window_does_not_repeat_the_last_windows_payloads(self):
        albums = [_album(f"Album {number}") for number in range(26)]
        run = _Run(
            *albums,
            editions={
                album.id: [_edition("spotify", f"al-{number}")]
                for number, album in enumerate(albums)
            },
        )
        payload = _payload("al-0", "t1")
        run.spotify.get_album_payloads.side_effect = [
            AlbumPayloads(found={"al-0": payload}),
            RuntimeError("quota"),
        ]

        result = await run()

        run.tracks.store_album_payloads.assert_awaited_once_with("spotify", [payload])
        # What the one call placed, counted once.
        assert result.summary_metrics.get("tracks_placed") == 2

    async def test_a_dry_run_reads_and_writes_nothing(self):
        album = _album()
        run = _Run(
            album,
            editions={album.id: [_edition("spotify", "al-1")]},
            spotify=AlbumPayloads(found={"al-1": _payload("al-1", "t1")}),
            search_release_groups=[_group()],
            lookup_release_group=_group(),
        )

        result = await run(dry_run=True)

        assert result.summary_metrics.get("resolved") == 1
        assert result.summary_metrics.get("mappings_seeded") == 1
        assert result.summary_metrics.get("editions_read") == 1
        run.records.upsert_records.assert_not_awaited()
        run.tracks.store_album_payloads.assert_not_awaited()
        run.albums.set_identity.assert_not_awaited()
        assert run.enriched == []


class TestTheStatedCredit:
    """What the primary edition says an album is by, against the import's guess."""

    def _run(self, album: Album, credit: str, **edition) -> _Run:
        payload = AlbumPayload(
            record=ConnectorAlbum(
                "spotify", "al-1", "Swim", artists=(ConnectorArtistCredit(credit),)
            ),
            positions=(),
        )
        return _Run(
            album,
            editions={
                album.id: [
                    _edition("spotify", "al-1", **{"is_primary": True} | edition)
                ]
            },
            spotify=AlbumPayloads(found={"al-1": payload}),
        )

    async def test_the_search_uses_it_and_the_window_stores_it(self):
        album = _album(artist=None)
        run = self._run(album, "Caribou")
        run.provider.search_release_groups.return_value = [_group()]
        run.provider.lookup_release_group.return_value = _group()

        _ = await run()

        run.provider.search_release_groups.assert_awaited_once_with("Swim", "Caribou")
        assert run.identities == [(album.id, "rg-swim")]
        ((stored,),) = run.albums.set_credits.await_args.args
        assert (stored.id, stored.artists_display) == (album.id, "Caribou")

    async def test_a_compilation_is_not_searched_by_the_saved_artist(self):
        album = _album("Now 45", "Caribou")
        run = self._run(album, "Various Artists")

        _ = await run()

        run.provider.search_release_groups.assert_not_awaited()
        ((stored,),) = run.albums.set_credits.await_args.args
        assert (stored.artists, stored.is_various) == ((), True)

    @pytest.mark.parametrize(
        ("credit", "edition"),
        [("Caribou", {}), ("Someone Else", {"is_primary": False})],
        ids=["the-same", "not-the-primary-edition"],
    )
    async def test_nothing_else_changes_the_credit(self, credit: str, edition: dict):
        run = self._run(_album(), credit, **edition)

        _ = await run()

        run.albums.set_credits.assert_not_awaited()
        run.provider.search_release_groups.assert_awaited_once_with("Swim", "Caribou")


class TestJoin:
    def _shared(self, *albums: Album) -> _Run:
        run = _Run(
            *albums, search_release_groups=[_group()], lookup_release_group=_group()
        )
        run.placement.find_by_release_groups.return_value = [
            ShelvedAlbum(
                album=evolve(album, release_group_mbid="rg-swim", album_type="album"),
                created_at=datetime(2026, 1, day, tzinfo=UTC),
                tracks=1,
                on_its_release=True,
            )
            for day, album in enumerate(albums, 1)
        ]
        return run

    async def test_two_albums_on_one_group_become_the_first(self):
        first, second = _album(), _album("Swim (Deluxe)")
        run = self._shared(first, second)
        timeline: list[str] = []
        record_calls(
            timeline, "ingest", run.uow.get_track_repository().acquire_ingest_lock
        )
        record_calls(timeline, "records", run.records.upsert_records)
        record_calls(timeline, "lock", run.albums.lock)
        record_calls(timeline, "merge", run.placement.merge)

        result = await run()

        run.placement.merge.assert_awaited_once_with(
            {second.id: first.id}, user_id=TEST_USER_ID
        )
        # An import takes its own lock first, then the records, then the albums.
        assert timeline == ["ingest", "ingest", "records", "lock", "merge"]
        ((claim,),) = run.records.claim_mappings.await_args.args
        assert claim["album_id"] == first.id
        ((event,),) = run.uow.get_resolution_recorder().record.await_args.args
        assert (event.event_type, event.entity_kind, event.track_id, event.payload) == (
            "superseded",
            "album",
            second.id,
            {"successor_id": str(first.id)},
        )
        assert result.summary_metrics.get("joined") == 1

    async def test_an_album_that_is_gone_is_neither_written_nor_claimed(self):
        """A window before this one joined it to another."""
        run = self._shared(_album())
        run.albums.lock.side_effect = AsyncMock(return_value=set())

        _ = await run()

        assert (run.identities, run.enriched) == ([], [])
        run.records.claim_mappings.assert_not_awaited()

    async def test_a_window_that_joins_nothing_never_holds_up_an_import(self):
        """Only the placement before the run does."""
        album = _album()
        run = _Run(
            album, search_release_groups=[_group()], lookup_release_group=_group()
        )
        timeline: list[str] = []
        record_calls(
            timeline, "ingest", run.uow.get_track_repository().acquire_ingest_lock
        )
        record_calls(timeline, "place", run.placement.link_stored_albums)
        record_calls(timeline, "identify", run.albums.set_identity)
        record_calls(timeline, "merge", run.placement.merge)

        result = await run()

        assert timeline == ["ingest", "place", "identify"]
        assert run.identities == [(album.id, "rg-swim")]
        assert result.summary_metrics.get("joined") == 0


class TestPlacingFirst:
    async def test_a_dry_run_places_nothing(self):
        run = _Run()
        run.placement.link_stored_albums.return_value = 1
        run.placement.list_named_only_tracks.return_value = [
            NamedTracks("Swim", "Caribou", (uuid7(),))
        ]
        run.placement.place_by_name.return_value = 1

        result = await run(dry_run=True)

        run.placement.link_stored_albums.assert_not_awaited()
        run.placement.place_by_name.assert_not_awaited()
        assert result.summary_metrics.get("tracks_on_albums") == 0

    async def test_ids_place_before_the_run_and_names_after_it(self):
        """The run is what learns which albums a name may lead to."""
        run = _Run()
        run.placement.list_named_only_tracks.return_value = [
            NamedTracks("Swim", "Caribou", (uuid7(),))
        ]
        run.placement.place_by_name.return_value = 1
        timeline: list[str] = []
        record_calls(timeline, "by id", run.placement.link_stored_albums)
        record_calls(timeline, "by name", run.placement.place_by_name)
        record_calls(timeline, "pick", run.albums.count_needing_enrichment)
        record_calls(
            timeline, "ingest", run.uow.get_track_repository().acquire_ingest_lock
        )

        result = await run()

        # Each write takes turns with an import.
        assert timeline == ["ingest", "by id", "pick", "ingest", "by name"]
        assert result.summary_metrics.get("tracks_on_albums") == 1

    async def test_a_busy_database_leaves_the_tracks_for_the_next_run(self):
        run = _Run(_album())
        run.placement.link_stored_albums.side_effect = Deadlock

        result = await run()

        assert result.summary_metrics.get("albums_processed") == 1
        assert result.summary_metrics.get("tracks_on_albums") == 0
