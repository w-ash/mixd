"""Unit tests for the album lookup.

What one batch decides: which album is asked about where, what counts as its
release group, what is saved when, and what an outage or a tie leaves behind.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from itertools import groupby
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

from attrs import evolve
import pytest

from src.application.connector_protocols import AlbumPayloadConnector
from src.application.use_cases.enrich_albums import (
    EnrichAlbumsCommand,
    EnrichAlbumsResult,
    EnrichAlbumsUseCase,
)
from src.domain.entities.album import Album, ConnectorAlbum
from src.domain.entities.album_facts import AlbumCover
from src.domain.entities.track import ArtistCredit, ConnectorArtistCredit
from src.domain.exceptions import ConnectorQuotaExhaustedError
from src.domain.matching.album_enrichment import (
    AlbumPayload,
    AlbumQuery,
    ReleaseGroup,
)
from src.domain.matching.album_resolution import ShelvedAlbum
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.repositories.album import AlbumEdition, AlbumIdentity
from tests.fixtures import TEST_USER_ID, make_mock_uow
from tests.fixtures.mocks import (
    make_mock_album_enrichment_provider,
    make_mock_album_placement_repo,
    make_mock_album_repo,
    make_mock_connector_provider,
    make_mock_connector_record_repo,
    make_mock_connector_repo,
    record_calls,
)

BARCODE = "880319463921"
SWIM = AlbumQuery("Swim", "Caribou")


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
    connector: str = "spotify",
    identifier: str = "al-1",
    *,
    title: str = "Swim",
    barcode: str | None = BARCODE,
    credit: str | None = None,
    is_mapped: bool = True,
    is_primary: bool = True,
    **record,
) -> AlbumEdition:
    """One edition; one without a barcode was never read."""
    record.setdefault("covers", (AlbumCover("https://img/1"),) if barcode else ())
    return AlbumEdition(
        ConnectorAlbum(
            connector,
            identifier,
            title,
            artists=(ConnectorArtistCredit(credit),) if credit else (),
            barcode=barcode,
            **record,
        ),
        is_mapped=is_mapped,
        is_primary=is_mapped and is_primary,
    )


def _payload(identifier: str = "al-1") -> AlbumPayload:
    return AlbumPayload(
        record=ConnectorAlbum("spotify", identifier, "Swim", artists=()), positions=()
    )


def _records_repo() -> MagicMock:
    """A connector-album cache that stores what it is given."""
    repo = make_mock_connector_record_repo()

    async def _echo(
        _connector: str, records: Sequence[ConnectorAlbum]
    ) -> dict[str, ConnectorAlbum]:
        return {record.connector_album_identifier: record for record in records}

    repo.upsert_records.side_effect = _echo
    return repo


type _Answers = BatchAnswers[str, AlbumPayload] | Exception | None


def _album_reader(answers: _Answers) -> AsyncMock:
    reader = AsyncMock(spec=AlbumPayloadConnector)
    if isinstance(answers, Exception):
        reader.get_album_payloads.side_effect = answers
    else:
        reader.get_album_payloads.return_value = answers or BatchAnswers()
    return reader


class _Batch:
    """One batch of albums, wired to fakes a test can read back."""

    def __init__(
        self,
        *albums: Album,
        editions: Mapping[UUID, list[AlbumEdition]] | None = None,
        spotify: _Answers = None,
        apple: _Answers = None,
        **provider: object,
    ) -> None:
        self.ids = [album.id for album in albums]
        self.provider = make_mock_album_enrichment_provider(**provider)
        self.albums = make_mock_album_repo(
            get_owned=list(albums), find_editions=editions or {}
        )
        self.placement = make_mock_album_placement_repo()
        self.records = _records_repo()
        self.tracks = make_mock_connector_repo()
        self.spotify = _album_reader(spotify)
        self.apple = _album_reader(apple)
        self.uow = make_mock_uow(
            album_repo=self.albums,
            album_placement_repo=self.placement,
            album_connector_repo=self.records,
            album_enrichment_provider=self.provider,
            connector_repo=self.tracks,
        )
        self.uow.get_service_connector_provider.return_value = (
            make_mock_connector_provider(
                get_connector={"spotify": self.spotify, "apple": self.apple}.get
            )
        )

    async def enrich(self) -> EnrichAlbumsResult:
        return await EnrichAlbumsUseCase().execute(
            EnrichAlbumsCommand(user_id=TEST_USER_ID, album_ids=self.ids), self.uow
        )

    @property
    def identities(self) -> list[tuple[UUID, str]]:
        return [
            (identity.album_id, identity.release_group_mbid)
            for call in self.albums.set_identity.await_args_list
            for identity in call.args[0]
        ]

    @property
    def looked_at(self) -> list[UUID]:
        return [
            album_id
            for call in self.albums.mark_enriched.await_args_list
            for album_id in call.args[0]
        ]

    @property
    def claims(self) -> list[Mapping[str, object]]:
        return [
            claim
            for call in self.records.claim_mappings.await_args_list
            for claim in call.args[0]
        ]


def _by_barcode(*groups: ReleaseGroup) -> BatchAnswers[str, list[ReleaseGroup]]:
    return BatchAnswers({BARCODE: list(groups)})


def _by_name(*groups: ReleaseGroup) -> BatchAnswers[AlbumQuery, list[ReleaseGroup]]:
    return BatchAnswers({SWIM: list(groups)})


class TestByBarcode:
    async def test_the_group_that_its_barcode_leads_to_is_the_albums(self):
        album = _album()
        released = datetime(2010, 4, 20, tzinfo=UTC)
        batch = _Batch(
            album,
            editions={album.id: [_edition()]},
            find_by_barcode=_by_barcode(_group()),
            get_release_groups=BatchAnswers({
                "rg-swim": _group(first_release_date=released)
            }),
        )

        result = await batch.enrich()

        batch.provider.find_by_barcode.assert_awaited_once_with([BARCODE])
        batch.provider.search_release_groups.assert_not_awaited()
        ((identity,),) = batch.albums.set_identity.await_args.args
        assert identity.release_group_mbid == "rg-swim"
        # Only the group's own record states the date.
        assert identity.release_date == released
        ((_, (record,)),) = (
            c.args for c in batch.records.upsert_records.await_args_list
        )
        # A group names itself as its family.
        assert record.family_identifier == record.connector_album_identifier
        (claim,) = batch.claims
        assert (claim["album_id"], claim["match_method"]) == (album.id, "mbid")
        assert claim["confidence_evidence"]["level"] == "barcode"
        assert (result.identified, result.unanswered) == (1, frozenset())

    async def test_a_barcode_with_no_answer_worth_taking_leaves_it_to_the_name(self):
        album = _album()
        batch = _Batch(
            album,
            editions={album.id: [_edition()]},
            find_by_barcode=_by_barcode(_group("rg-1"), _group("rg-2")),
            search_release_groups=_by_name(_group()),
        )

        _ = await batch.enrich()

        assert batch.identities == [(album.id, "rg-swim")]
        batch.provider.get_release_groups.assert_not_awaited()

    async def test_a_best_of_that_only_a_song_is_on_does_not_say_what_it_is(self):
        """MusicBrainz knows the best-of's barcode, and its artist is the album's."""
        album = _album()
        best_of = _edition(
            identifier="best-of",
            is_mapped=False,
            format="compilation",
        )
        own = _edition(barcode="1", format="album")
        batch = _Batch(
            album,
            editions={album.id: [best_of, own]},
            find_by_barcode=_by_barcode(_group("rg-best-of", "The Best Of")),
            get_release_groups=BatchAnswers({"rg-best-of": _group("rg-best-of")}),
            search_release_groups=_by_name(
                _group(), _group("rg-single", album_type="single")
            ),
        )

        _ = await batch.enrich()

        batch.provider.find_by_barcode.assert_awaited_once_with(["1"])
        assert batch.identities == [(album.id, "rg-swim")]


class TestByName:
    async def test_the_one_group_with_its_title_and_artist_is_the_albums(self):
        album = _album("Swim (Deluxe Edition) - EP")
        batch = _Batch(album, search_release_groups=_by_name(_group(album_type="ep")))

        _ = await batch.enrich()

        batch.provider.find_by_barcode.assert_not_awaited()
        batch.provider.search_release_groups.assert_awaited_once_with([SWIM])
        (claim,) = batch.claims
        assert claim["confidence_evidence"]["level"] == "stripped_title"

    async def test_the_services_format_tells_an_album_from_its_single(self):
        album = _album()
        batch = _Batch(
            album,
            editions={album.id: [_edition(format="single")]},
            search_release_groups=_by_name(
                _group("rg-album"), _group("rg-single", album_type="single")
            ),
        )

        _ = await batch.enrich()

        assert batch.identities == [(album.id, "rg-single")]

    async def test_a_tie_identifies_nothing_and_counts_as_an_answer(self):
        album = _album()
        batch = _Batch(
            album, search_release_groups=_by_name(_group("rg-1"), _group("rg-2"))
        )

        result = await batch.enrich()

        assert batch.identities == []
        assert batch.looked_at == [album.id]
        assert (result.identified, result.unanswered) == (0, frozenset())

    async def test_an_album_with_no_single_artist_is_never_searched(self):
        album = _album("Greatest Hits", None)
        batch = _Batch(album)

        _ = await batch.enrich()

        batch.provider.search_release_groups.assert_not_awaited()
        assert batch.looked_at == [album.id]

    async def test_an_identified_album_is_not_asked_about_again(self):
        album = _album(release_group_mbid="rg-swim")
        batch = _Batch(album, editions={album.id: [_edition()]})

        _ = await batch.enrich()

        batch.provider.find_by_barcode.assert_not_awaited()
        batch.provider.search_release_groups.assert_not_awaited()
        assert batch.looked_at == [album.id]


class TestOutage:
    """An album that a service did not answer for stays due."""

    async def test_a_barcode_left_open_is_not_replaced_by_the_name(self):
        album, without_one = _album("Up in Flames"), _album()
        batch = _Batch(
            album,
            without_one,
            editions={album.id: [_edition()]},
            find_by_barcode=BatchAnswers(unanswered=frozenset({BARCODE})),
            search_release_groups=_by_name(_group()),
        )

        result = await batch.enrich()

        batch.provider.search_release_groups.assert_awaited_once_with([SWIM])
        assert batch.identities == [(without_one.id, "rg-swim")]
        assert batch.looked_at == [without_one.id]
        assert result.unanswered == {album.id}

    @pytest.mark.parametrize(
        ("groups", "is_outage"),
        [
            (BatchAnswers(unanswered=frozenset({"rg-swim"})), True),
            (BatchAnswers(), False),
        ],
        ids=["no-answer", "not-in-the-search-yet"],
    )
    async def test_a_group_that_cannot_be_read_is_not_stored_without_a_date(
        self, groups: BatchAnswers[str, ReleaseGroup], is_outage: bool
    ):
        album = _album()
        batch = _Batch(
            album,
            editions={album.id: [_edition()]},
            find_by_barcode=_by_barcode(_group()),
            get_release_groups=groups,
        )

        result = await batch.enrich()

        assert (batch.identities, batch.looked_at) == ([], [])
        assert (result.unanswered, result.is_outage) == ({album.id}, is_outage)

    async def test_a_search_left_open_costs_only_its_own_albums(self):
        found, lost = _album(), _album("Lost")
        batch = _Batch(
            found,
            lost,
            search_release_groups=BatchAnswers(
                {SWIM: [_group()]}, frozenset({AlbumQuery("Lost", "Caribou")})
            ),
        )

        result = await batch.enrich()

        assert batch.identities == [(found.id, "rg-swim")]
        assert batch.looked_at == [found.id]
        assert (result.unanswered, result.is_outage) == ({lost.id}, False)

    async def test_it_is_an_outage_when_neither_barcode_nor_name_got_an_answer(self):
        """An album that MusicBrainz isn't asked about says nothing of it."""
        coded, named, various = _album(), _album("Lost"), _album("Now 45", None)
        batch = _Batch(
            coded,
            named,
            various,
            editions={coded.id: [_edition()]},
            find_by_barcode=BatchAnswers(unanswered=frozenset({BARCODE})),
            search_release_groups=BatchAnswers(
                unanswered=frozenset({AlbumQuery("Lost", "Caribou")})
            ),
        )

        result = await batch.enrich()

        assert (result.unanswered, result.is_outage) == ({coded.id, named.id}, True)

    async def test_a_service_that_is_down_is_no_outage(self):
        """Not either when MusicBrainz is asked nothing, or knows nothing."""
        known, unknown = _album(release_group_mbid="rg-swim"), _album()
        for album in (known, unknown):
            batch = _Batch(
                album,
                editions={album.id: [_edition(barcode=None)]},
                spotify=ConnectorQuotaExhaustedError("spotify"),
            )

            result = await batch.enrich()

            assert (result.unanswered, result.is_outage) == ({album.id}, False)

    @pytest.mark.parametrize(
        "spotify",
        [
            ConnectorQuotaExhaustedError("spotify"),
            RuntimeError("no such connector"),
            BatchAnswers(unanswered=frozenset({"al-1"})),
        ],
        ids=["quota", "fault", "unanswered"],
    )
    async def test_without_spotify_the_identity_is_kept_and_the_album_stays_due(
        self, spotify: BatchAnswers[str, AlbumPayload] | Exception
    ):
        unread, not_on_spotify = _album(), _album("Up in Flames")
        batch = _Batch(
            unread,
            not_on_spotify,
            editions={unread.id: [_edition(barcode=None)]},
            spotify=spotify,
            search_release_groups=_by_name(_group()),
        )

        result = await batch.enrich()

        batch.tracks.store_album_payloads.assert_not_awaited()
        assert batch.identities == [(unread.id, "rg-swim")]
        assert batch.looked_at == [not_on_spotify.id]
        assert result.unanswered == {unread.id}


class TestServices:
    async def test_one_that_fails_costs_only_its_own_albums(self):
        both, on_apple = _album(), _album("Up in Flames")
        unread = {"barcode": None}
        batch = _Batch(
            both,
            on_apple,
            editions={
                both.id: [_edition(**unread), _edition("apple", "ap-1", **unread)],
                on_apple.id: [_edition("apple", "ap-2", **unread)],
            },
            spotify=ConnectorQuotaExhaustedError("spotify"),
            apple=BatchAnswers({"ap-1": _payload("ap-1"), "ap-2": _payload("ap-2")}),
        )

        result = await batch.enrich()

        batch.apple.get_album_payloads.assert_awaited_once_with(["ap-1", "ap-2"])
        ((service, stored),) = (
            call.args for call in batch.tracks.store_album_payloads.await_args_list
        )
        assert (service, len(stored)) == ("apple", 2)
        assert batch.looked_at == [on_apple.id]
        assert result.unanswered == {both.id}

    async def test_only_the_editions_never_read_are_read(self):
        album, payload = _album(), _payload()
        batch = _Batch(
            album,
            editions={
                album.id: [
                    _edition(identifier="al-read"),
                    _edition(identifier="al-1", barcode=None),
                    _edition("tidal", "t-1", barcode=None),
                ]
            },
            spotify=BatchAnswers({"al-1": payload}),
        )

        _ = await batch.enrich()

        batch.spotify.get_album_payloads.assert_awaited_once_with(["al-1"])
        batch.tracks.store_album_payloads.assert_awaited_once_with("spotify", [payload])

    async def test_an_edition_that_only_a_song_is_on_is_read_if_it_has_the_title(self):
        album = _album()
        batch = _Batch(
            album,
            editions={
                album.id: [
                    _edition(
                        identifier="al-1",
                        barcode=None,
                        title="Swim (Deluxe) - Single",
                        is_mapped=False,
                    ),
                    _edition(
                        identifier="best-of",
                        barcode=None,
                        title="The Best Of",
                        is_mapped=False,
                    ),
                    # Its own edition can have a title that the user's doesn't.
                    _edition(identifier="al-2", barcode=None, title="Swim XX"),
                ]
            },
        )

        _ = await batch.enrich()

        batch.spotify.get_album_payloads.assert_awaited_once_with(["al-1", "al-2"])

    async def test_what_it_said_is_saved_before_musicbrainz_is_asked(self):
        """And nothing is read or written while a service is asked."""
        album = _album()
        batch = _Batch(
            album,
            editions={album.id: [_edition(barcode=None)]},
            spotify=BatchAnswers({"al-1": _payload()}),
            search_release_groups=_by_name(_group()),
        )
        timeline: list[str] = []
        record_calls(timeline, "spotify", batch.spotify.get_album_payloads)
        record_calls(timeline, "musicbrainz", batch.provider.search_release_groups)
        record_calls(
            timeline,
            "database",
            batch.albums.find_editions,
            batch.albums.get_owned,
            batch.tracks.store_album_payloads,
            batch.albums.set_identity,
            batch.records.claim_mappings,
        )
        record_calls(timeline, "commit", batch.uow.commit_batch, batch.uow.commit)

        _ = await batch.enrich()

        assert [event for event, _ in groupby(timeline)] == [
            "database",
            "commit",
            "spotify",
            "database",
            "commit",
            "musicbrainz",
            "database",
            "commit",
        ]


class TestTheStatedCredit:
    """What the primary edition says an album is by, against the import's guess."""

    async def test_the_search_uses_it_and_it_is_stored(self):
        album = _album(artist=None)
        batch = _Batch(
            album,
            editions={album.id: [_edition(barcode=None, credit="Caribou")]},
            search_release_groups=_by_name(_group()),
        )

        _ = await batch.enrich()

        batch.provider.search_release_groups.assert_awaited_once_with([SWIM])
        ((stored,),) = batch.albums.set_credits.await_args.args
        assert (stored.id, stored.artists_display) == (album.id, "Caribou")

    async def test_a_compilation_is_not_searched_by_the_saved_artist(self):
        album = _album("Now 45", "Caribou")
        batch = _Batch(album, editions={album.id: [_edition(credit="Various Artists")]})

        _ = await batch.enrich()

        batch.provider.search_release_groups.assert_not_awaited()
        ((stored,),) = batch.albums.set_credits.await_args.args
        assert (stored.artists, stored.is_various) == ((), True)

    @pytest.mark.parametrize(
        ("credit", "is_primary"),
        [("Caribou", True), ("Someone Else", False)],
        ids=["the-same", "not-the-primary-edition"],
    )
    async def test_nothing_else_changes_the_credit(self, credit: str, is_primary: bool):
        album = _album()
        batch = _Batch(
            album,
            editions={album.id: [_edition(credit=credit, is_primary=is_primary)]},
            search_release_groups=_by_name(_group()),
        )

        _ = await batch.enrich()

        batch.albums.set_credits.assert_not_awaited()
        # Found under the credit that it had.
        assert batch.identities == [(album.id, "rg-swim")]


async def test_what_the_barcodes_found_is_saved_before_the_names_are_asked():
    """So a lookup that is cut off keeps what it has."""
    by_code, by_name = _album("Up in Flames"), _album()
    group = _group("rg-flames", "Up in Flames")
    batch = _Batch(
        by_code,
        by_name,
        editions={by_code.id: [_edition()]},
        find_by_barcode=_by_barcode(group),
        get_release_groups=BatchAnswers({"rg-flames": group}),
    )
    batch.provider.search_release_groups.side_effect = TimeoutError
    timeline: list[str] = []
    record_calls(timeline, "write", batch.albums.set_identity)
    record_calls(timeline, "commit", batch.uow.commit_batch)

    with pytest.raises(TimeoutError):
        _ = await batch.enrich()

    assert timeline[-2:] == ["write", "commit"]
    assert batch.identities == [(by_code.id, "rg-flames")]
    assert batch.looked_at == [by_code.id]


def _shelve(album: Album, *editions: AlbumEdition, day: int = 1) -> ShelvedAlbum:
    return ShelvedAlbum(
        album=album,
        created_at=datetime(2026, 1, day, tzinfo=UTC),
        tracks=1,
        editions=tuple(edition.record for edition in editions),
    )


class TestOneBarcode:
    """Two of the user's albums, each on one service, with one barcode."""

    def _pair(self, *, spotify: _Answers = None, **newer: object) -> _Batch:
        older, other = _album(), _album(**newer)
        of_older = _edition(credit="Caribou", format="album")
        of_other = _edition("apple", "ap-1", credit="Caribou", format="album")
        batch = _Batch(
            older,
            other,
            editions={
                older.id: [
                    of_older,
                    *([_edition(identifier="al-2", barcode=None)] if spotify else []),
                ],
                other.id: [of_other],
            },
            spotify=spotify,
        )
        batch.placement.find_by_barcodes.return_value = [
            _shelve(older, of_older, day=1),
            _shelve(other, of_other, day=2),
        ]

        async def _merged(*_: object, **__: object) -> None:
            batch.albums.get_owned.return_value = [older]

        batch.placement.merge.side_effect = _merged
        return batch

    async def test_they_are_one_before_musicbrainz_is_asked(self):
        released = datetime(2010, 4, 20, tzinfo=UTC)
        batch = self._pair(
            release_group_mbid="rg-swim",
            album_type="album",
            secondary_types={"live"},
            release_date=released,
        )
        older, other = batch.ids
        timeline: list[str] = []
        ingest_lock = batch.uow.get_track_repository().acquire_ingest_lock
        record_calls(timeline, "read", batch.placement.find_by_barcodes)
        record_calls(timeline, "ingest", ingest_lock)
        record_calls(timeline, "lock", batch.albums.lock)
        record_calls(timeline, "merge", batch.placement.merge)
        record_calls(timeline, "commit", batch.uow.commit_batch)
        record_calls(timeline, "musicbrainz", batch.provider.find_by_barcode)

        _ = await batch.enrich()

        batch.placement.merge.assert_awaited_once_with(
            {other: older}, user_id=TEST_USER_ID
        )
        # What the services said is committed first, so that a second lookup sees
        # it. What was read before the locks can have changed.
        assert timeline[:7] == [
            "commit",
            "read",
            "ingest",
            "lock",
            "read",
            "merge",
            "commit",
        ]
        # The album that stays takes the identity of the one that goes.
        assert batch.albums.set_identity.await_args_list[0].args == (
            [AlbumIdentity(older, "rg-swim", "album", frozenset({"live"}), released)],
        )
        ((event,),) = batch.uow.get_resolution_recorder().record.await_args.args
        assert (event.event_type, event.track_id, event.payload) == (
            "superseded",
            other,
            {"successor_id": str(older)},
        )
        assert batch.looked_at == [older]

    async def test_an_album_with_an_unread_edition_waits(self):
        """The one that it would become part of counts as read, and is never due."""
        batch = self._pair(spotify=RuntimeError("down"))
        older, other = batch.ids
        newer, elder = batch.placement.find_by_barcodes.return_value
        batch.placement.find_by_barcodes.return_value = [
            evolve(newer, created_at=elder.created_at),
            evolve(elder, created_at=newer.created_at),
        ]

        result = await batch.enrich()

        batch.placement.merge.assert_not_awaited()
        assert result.unanswered == {older}
        assert batch.looked_at == [other]

    async def test_an_album_that_came_after_the_locks_waits(self):
        """The second read shows it, but nothing keeps others from changing it."""
        batch = self._pair()
        older, other = batch.ids
        both = batch.placement.find_by_barcodes.return_value
        third = _album()
        shelved = [
            *both,
            _shelve(third, _edition("apple", "ap-9", credit="Caribou"), day=3),
        ]
        batch.placement.find_by_barcodes.side_effect = [both, shelved]

        _ = await batch.enrich()

        batch.placement.merge.assert_awaited_once_with(
            {other: older}, user_id=TEST_USER_ID
        )

    async def test_an_edition_that_only_a_song_is_on_is_mapped(self):
        album = _album()
        own = _edition(credit="Caribou")
        same = _edition("apple", "ap-1", credit="Caribou", is_mapped=False)
        single = _edition(
            "apple", "ap-2", credit="Caribou", format="single", is_mapped=False
        )
        lp = evolve(own, record=evolve(own.record, format="album"))
        batch = _Batch(album, editions={album.id: [lp, same, single]})
        batch.placement.find_by_barcodes.return_value = [_shelve(album, lp)]

        _ = await batch.enrich()

        (claim,) = batch.claims
        assert claim["connector_album_id"] == same.record.id
        assert (claim["album_id"], claim["match_method"]) == (album.id, "direct")
        assert claim["confidence_evidence"]["level"] == "barcode"


class TestJoin:
    def _shared(self, *albums: Album) -> _Batch:
        batch = _Batch(
            *albums,
            search_release_groups=_by_name(_group()),
        )
        edition = ConnectorAlbum(
            "spotify",
            "al-1",
            "Swim",
            artists=(ConnectorArtistCredit("Caribou"),),
            format="album",
        )
        batch.placement.find_by_release_groups.return_value = [
            ShelvedAlbum(
                album=evolve(album, release_group_mbid="rg-swim", album_type="album"),
                created_at=datetime(2026, 1, day, tzinfo=UTC),
                tracks=1,
                editions=(edition,),
            )
            for day, album in enumerate(albums, 1)
        ]
        return batch

    async def test_two_albums_on_one_group_become_the_first(self):
        first, second = _album(), _album("Swim (Deluxe)")
        batch = self._shared(first, second)
        timeline: list[str] = []
        ingest_lock = batch.uow.get_track_repository().acquire_ingest_lock
        record_calls(timeline, "ingest", ingest_lock)
        record_calls(timeline, "records", batch.records.upsert_records)
        record_calls(timeline, "lock", batch.albums.lock)
        record_calls(timeline, "merge", batch.placement.merge)

        _ = await batch.enrich()

        batch.placement.merge.assert_awaited_once_with(
            {second.id: first.id}, user_id=TEST_USER_ID
        )
        # An import takes its own lock first, then the records, then the albums.
        assert timeline == ["ingest", "records", "lock", "merge"]
        (claim,) = batch.claims
        assert claim["album_id"] == first.id
        batch.albums.link_credit_artists.assert_awaited_once_with(
            [first.id], user_id=TEST_USER_ID
        )
        ((event,),) = batch.uow.get_resolution_recorder().record.await_args.args
        assert (event.event_type, event.entity_kind, event.track_id, event.payload) == (
            "superseded",
            "album",
            second.id,
            {"successor_id": str(first.id)},
        )

    async def test_an_album_that_is_gone_is_neither_written_nor_claimed(self):
        """Another batch joined it to one since it was read."""
        batch = self._shared(_album())
        batch.albums.lock.side_effect = AsyncMock(return_value=set())

        _ = await batch.enrich()

        assert (batch.identities, batch.looked_at) == ([], [])
        assert batch.claims == []

    async def test_a_batch_that_joins_nothing_never_holds_up_an_import(self):
        album = _album()
        batch = _Batch(album, search_release_groups=_by_name(_group()))

        _ = await batch.enrich()

        assert batch.identities == [(album.id, "rg-swim")]
        batch.uow.get_track_repository().acquire_ingest_lock.assert_not_awaited()
