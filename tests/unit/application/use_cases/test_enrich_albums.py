"""Unit tests for the album-enrichment operation.

What the operation decides: how an album is identified and at what cost, what
a window fills in from Spotify, and what a fault or a tie leaves behind. The
loop itself is covered through the artist recipe in ``test_enrich_artists.py``.
"""

from collections.abc import Mapping, Sequence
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
        assert group.connector_album_identifier == "rg-swim"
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
        run = _Run(
            album,
            editions={album.id: [_edition("musicbrainz", "rel-now", "Now 38")]},
            search_release_groups=[_group()],
            lookup_release_group=_group(),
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
        run.albums.touch.assert_awaited_once_with([album.id], user_id=TEST_USER_ID)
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
        run.albums.touch.assert_not_awaited()
