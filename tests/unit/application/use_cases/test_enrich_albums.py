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

import pytest

from src.application.connector_protocols import AlbumPayloadConnector
from src.application.use_cases.enrich_albums import (
    EnrichAlbumsCommand,
    EnrichAlbumsUseCase,
)
from src.domain.entities.album import Album, ConnectorAlbum
from src.domain.entities.operations import OperationResult
from src.domain.entities.track import ArtistCredit
from src.domain.exceptions import ServiceUnavailableError, SpotifyQuotaExhaustedError
from src.domain.matching.album_enrichment import (
    AlbumPayload,
    AlbumPayloads,
    Release,
    ReleaseGroup,
    TrackPosition,
)
from src.domain.repositories.album import AlbumEdition
from src.domain.repositories.mapping import MappingAssertion
from tests.fixtures import TEST_USER_ID, make_mock_uow
from tests.fixtures.mocks import (
    make_mock_album_enrichment_provider,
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
    connector: str, identifier: str, title: str = "Swim", *, tracks: int = 2
) -> AlbumEdition:
    return AlbumEdition(
        ConnectorAlbum(connector, identifier, title, artists=()), tracks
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
        self.records = records or _records_repo()
        self.tracks = make_mock_connector_repo(store_album_payloads=2)
        self.spotify = AsyncMock(spec=AlbumPayloadConnector)
        if isinstance(spotify, Exception):
            self.spotify.get_album_payloads.side_effect = spotify
        else:
            self.spotify.get_album_payloads.return_value = spotify or AlbumPayloads()
        self.uow = make_mock_uow(
            album_repo=self.albums,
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
        run = _Run(_album("Greatest Hits", None))

        _ = await run()

        run.provider.search_release_groups.assert_not_awaited()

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

        assert run.uow.savepoint.call_count == 3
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
        # The candidate read, and each window.
        assert run.uow.commit_batch.await_count == 3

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
        run.spotify.get_album_payloads.side_effect = [
            AlbumPayloads(found={"al-0": _payload("al-0", "t1")}),
            RuntimeError("quota"),
        ]

        _ = await run()

        run.tracks.store_album_payloads.assert_awaited_once()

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
