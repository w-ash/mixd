"""Unit tests for the artist lookup.

What one batch decides: which evidence names an artist, what is stored of it,
and what an outage or a tie leaves behind.
"""

from collections.abc import Mapping, Sequence
from itertools import groupby
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from src.application.use_cases.enrich_artists import (
    EnrichArtistsCommand,
    EnrichArtistsResult,
    EnrichArtistsUseCase,
)
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.matching.artist_enrichment import ArtistAliasRecord, ArtistLookup
from src.domain.matching.artist_groups import ArtistGroup
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.repositories.connector_record import MappedRecord
from tests.fixtures import (
    TEST_USER_ID,
    make_artist,
    make_mock_artist_alias_repo,
    make_mock_artist_group_repo,
    make_mock_artist_repo,
    make_mock_connector_record_repo,
    make_mock_uow,
)
from tests.fixtures.mocks import make_mock_artist_enrichment_provider, record_calls

TEED = ArtistLookup(
    mbid="mb-teed",
    name="Totally Enormous Extinct Dinosaurs",
    kind="person",
    disambiguation="Orlando Higginbottom",
    aliases=(ArtistAliasRecord(name="TEED", alias_type="Artist name"),),
)


def _mapped(identifier: str, connector: str = "spotify") -> MappedRecord:
    return MappedRecord(
        record=ConnectorArtist(connector, identifier, "TEED"),
        match_method="direct",
        confidence=100,
        is_primary=True,
    )


class _Batch:
    """One batch of artists, wired to fakes a test can read back."""

    def __init__(
        self,
        *artists: Artist,
        pages: Mapping[UUID, Sequence[MappedRecord]] | None = None,
        asked: Sequence[Artist] | None = None,
        groups: Sequence[ArtistGroup] = (),
        **provider: object,
    ) -> None:
        self.ids = [artist.id for artist in (asked or artists)]
        self.provider = make_mock_artist_enrichment_provider(**provider)
        self.artists = make_mock_artist_repo(get_owned=list(artists))
        self.aliases = make_mock_artist_alias_repo()
        self.records = _records_repo(get_full_mappings=dict(pages or {}))
        self.groups = make_mock_artist_group_repo(*groups)
        self.uow = make_mock_uow(
            artist_repo=self.artists,
            artist_connector_repo=self.records,
            artist_alias_repo=self.aliases,
            artist_group_repo=self.groups,
            artist_enrichment_provider=self.provider,
        )

    async def enrich(self) -> EnrichArtistsResult:
        return await EnrichArtistsUseCase().execute(
            EnrichArtistsCommand(user_id=TEST_USER_ID, artist_ids=self.ids), self.uow
        )

    @property
    def identities(self) -> list[tuple[UUID, str, str | None]]:
        return [
            (identity.artist_id, identity.mbid, identity.kind)
            for call in self.artists.set_identity.await_args_list
            for identity in call.args[0]
        ]

    @property
    def page_mbids(self) -> dict[UUID, str | None]:
        """What the batch stored as the artist that the pages lead to."""
        return {
            artist_id: mbid
            for call in self.artists.set_page_mbids.await_args_list
            for artist_id, mbid in call.args[0].items()
        }

    @property
    def stored_records(self) -> set[str]:
        return {
            record.connector_artist_identifier
            for call in self.records.upsert_records.await_args_list
            for record in call.args[1]
        }

    @property
    def looked_at(self) -> set[UUID]:
        return {
            artist_id
            for call in self.artists.mark_enriched.await_args_list
            for artist_id in call.args[0]
        }

    @property
    def claims(self) -> list[Mapping[str, object]]:
        return [
            claim
            for call in self.records.claim_mappings.await_args_list
            for claim in call.args[0]
        ]


def _records_repo(**overrides: object) -> MagicMock:
    """A connector-artist cache that stores what it is given."""
    repo = make_mock_connector_record_repo(**overrides)

    async def _echo(
        _connector: str, records: Sequence[ConnectorArtist]
    ) -> dict[str, ConnectorArtist]:
        return {record.connector_artist_identifier: record for record in records}

    repo.upsert_records.side_effect = _echo
    return repo


class TestByPage:
    async def test_the_artist_its_spotify_page_belongs_to_is_the_one(self):
        """Also under another name: the link is an id, and a name is not."""
        artist = make_artist("T.E.E.D. (official)")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("sp-1"), _mapped("lfm-1", "lastfm")]},
            find_by_page=BatchAnswers({("spotify", "sp-1"): ["mb-teed"]}),
            get_artists=BatchAnswers({"mb-teed": TEED}),
        )

        result = await batch.enrich()

        batch.provider.find_by_page.assert_awaited_once_with([
            ("lastfm", "lfm-1"),
            ("spotify", "sp-1"),
        ])
        batch.provider.search_artists.assert_not_awaited()
        assert batch.identities == [(artist.id, "mb-teed", "person")]
        assert batch.looked_at == {artist.id}
        (claim,) = batch.claims
        assert (claim["artist_id"], claim["match_method"]) == (artist.id, "mbid")
        assert claim["confidence_evidence"]["level"] == "connector_id"
        assert (result.identified, result.unanswered) == (1, frozenset())

    async def test_its_own_name_and_its_aliases_are_stored(self):
        artist = make_artist("TEED")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("sp-1")]},
            find_by_page=BatchAnswers({("spotify", "sp-1"): ["mb-teed"]}),
            get_artists=BatchAnswers({"mb-teed": TEED}),
        )

        _ = await batch.enrich()

        ((_, (record,)),) = (
            c.args for c in batch.records.upsert_records.await_args_list
        )
        assert record.name == "Totally Enormous Extinct Dinosaurs"
        assert record.raw_metadata["disambiguation"] == "Orlando Higginbottom"
        ((record_ids, rows),) = (
            c.args for c in batch.aliases.replace_aliases.await_args_list
        )
        assert record_ids == [record.id]
        assert [(row.name, row.is_primary) for row in rows] == [
            ("Totally Enormous Extinct Dinosaurs", True),
            ("TEED", False),
        ]

    @pytest.mark.parametrize(
        "links",
        [
            {("spotify", "sp-1"): ["mb-teed", "mb-other"]},
            {("spotify", "sp-1"): ["mb-teed"], ("spotify", "sp-2"): ["mb-other"]},
            {},
        ],
        ids=["one-page-two-artists", "two-pages-two-artists", "no-link"],
    )
    async def test_pages_that_do_not_lead_to_one_artist_leave_it_to_the_name(
        self, links: dict[str, list[str]]
    ):
        artist = make_artist("TEED")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("sp-1"), _mapped("sp-2")]},
            find_by_page=BatchAnswers(links),
            search_artists=BatchAnswers({"TEED": [TEED]}),
        )

        _ = await batch.enrich()

        assert batch.identities == [(artist.id, "mb-teed", "person")]
        assert batch.claims[0]["confidence_evidence"]["level"] == "alias_name"


class TestByItsOwnId:
    async def test_an_identified_artist_keeps_its_id_and_its_page_is_followed(self):
        """The name found the famous TEED. The page says that this is another act."""
        artist = make_artist("TEED", mbid="mb-teed")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("sp-1")]},
            find_by_page=BatchAnswers({("spotify", "sp-1"): ["mb-stray"]}),
            get_artists=BatchAnswers({
                "mb-teed": TEED,
                "mb-stray": ArtistLookup("mb-stray", "TEED"),
            }),
        )

        _ = await batch.enrich()

        batch.provider.search_artists.assert_not_awaited()
        assert batch.identities == [(artist.id, "mb-teed", "person")]
        assert batch.claims[0]["confidence_evidence"]["level"] == "mbid"
        assert batch.page_mbids == {artist.id: "mb-stray"}
        # The record of the page's artist is what describes the act.
        assert batch.stored_records == {"mb-teed", "mb-stray"}

    async def test_an_id_that_musicbrainz_lost_is_kept_and_not_searched_by_name(self):
        """The name can lead to someone else."""
        artist = make_artist("Justice", mbid="mb-gone")
        batch = _Batch(artist)

        result = await batch.enrich()

        batch.provider.search_artists.assert_not_awaited()
        assert batch.identities == []
        assert batch.looked_at == {artist.id}
        assert result.unanswered == frozenset()


class TestWhereThePagesLead:
    async def test_a_page_that_leads_to_one_artist_is_told_from_one_that_does_not(
        self,
    ):
        linked, torn, unlinked, pageless = (make_artist(f"A{n}") for n in range(4))
        batch = _Batch(
            linked,
            torn,
            unlinked,
            pageless,
            pages={
                linked.id: [_mapped("sp-1")],
                torn.id: [_mapped("sp-2")],
                unlinked.id: [_mapped("sp-3")],
            },
            find_by_page=BatchAnswers({
                ("spotify", "sp-1"): ["mb-teed"],
                ("spotify", "sp-2"): ["mb-teed", "mb-other"],
            }),
            get_artists=BatchAnswers({"mb-teed": TEED}),
        )

        _ = await batch.enrich()

        assert batch.page_mbids == {
            linked.id: "mb-teed",
            torn.id: None,
            unlinked.id: None,
        }

    async def test_a_page_that_nobody_can_be_asked_about_says_nothing(self):
        """Else a Last.fm name would undo what an earlier look stored."""
        artist = make_artist("TEED", mbid="mb-teed")
        page = ("lastfm", "TEED")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("TEED", "lastfm")]},
            find_by_page=BatchAnswers(unusable=frozenset({page})),
            get_artists=BatchAnswers({"mb-teed": TEED}),
        )

        _ = await batch.enrich()

        batch.provider.find_by_page.assert_awaited_once_with([page])
        assert batch.page_mbids == {}
        assert batch.looked_at == {artist.id}

    async def test_the_pages_of_two_services_have_to_agree(self):
        artist = make_artist("TEED")
        spotify, apple = ("spotify", "sp-1"), ("apple", "ap-1")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("sp-1"), _mapped("ap-1", "apple")]},
            find_by_page=BatchAnswers({spotify: ["mb-teed"], apple: ["mb-other"]}),
        )

        _ = await batch.enrich()

        assert batch.page_mbids == {artist.id: None}

    async def test_a_link_to_a_merged_artist_is_stored_under_the_newer_id(self):
        artist = make_artist("TEED")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("sp-1")]},
            find_by_page=BatchAnswers({("spotify", "sp-1"): ["mb-old"]}),
            get_artists=BatchAnswers({"mb-old": TEED}),
        )

        _ = await batch.enrich()

        assert batch.page_mbids == {artist.id: "mb-teed"}
        assert batch.identities == [(artist.id, "mb-teed", "person")]

    async def test_the_artists_that_are_shown_with_it_are_looked_up_too(self):
        lead = make_artist("TEED", mbid="mb-teed")
        member = make_artist("T.E.E.D.", mbid="mb-teed", lead_id=lead.id)
        group = ArtistGroup(lead.id, {lead.id: "mb-teed", member.id: "mb-teed"})
        batch = _Batch(
            lead,
            member,
            asked=[member],
            groups=[group],
            pages={lead.id: [_mapped("sp-1")], member.id: [_mapped("sp-2")]},
            find_by_page=BatchAnswers({
                ("spotify", "sp-1"): ["mb-teed"],
                ("spotify", "sp-2"): ["mb-teed"],
            }),
            get_artists=BatchAnswers({"mb-teed": TEED}),
        )

        result = await batch.enrich()

        assert set(batch.artists.get_owned.await_args.args[0]) == {lead.id, member.id}
        assert batch.looked_at == {lead.id, member.id}
        # Only for the artist that was asked about.
        assert (result.identified, result.unanswered) == (1, frozenset())

    async def test_half_an_answer_about_a_group_moves_no_page(self):
        """The member's page leads elsewhere now. The lead's can too, but there is
        no answer for it yet. So the two are not parted, and both stay due."""
        lead = make_artist("TEED", mbid="mb-teed")
        member = make_artist("TEED", mbid="mb-teed", lead_id=lead.id)
        alone = make_artist("Caribou")
        batch = _Batch(
            lead,
            member,
            alone,
            asked=[member, alone],
            groups=[ArtistGroup(lead.id, {lead.id: "mb-teed", member.id: "mb-teed"})],
            pages={
                lead.id: [_mapped("sp-1")],
                member.id: [_mapped("sp-2")],
                alone.id: [_mapped("sp-3")],
            },
            find_by_page=BatchAnswers(
                {("spotify", "sp-2"): ["mb-new"], ("spotify", "sp-3"): ["mb-new"]},
                frozenset({("spotify", "sp-1")}),
            ),
            get_artists=BatchAnswers({
                "mb-teed": TEED,
                "mb-new": ArtistLookup("mb-new", "TEED"),
            }),
        )

        result = await batch.enrich()

        assert batch.page_mbids == {alone.id: "mb-new"}
        assert batch.looked_at == {alone.id}
        # Only of the artists that were asked about.
        assert result.unanswered == {member.id}

    async def test_an_artist_that_the_search_lacks_holds_up_nobody_else(self):
        """An editor made it a short time ago. The link alone says that the two
        are one act, and only the artist without an id of its own waits."""
        lead = make_artist("TEED", mbid="mb-teed")
        member = make_artist("T.E.E.D.", lead_id=lead.id)
        batch = _Batch(
            lead,
            member,
            groups=[ArtistGroup(lead.id, {lead.id: None, member.id: None})],
            pages={lead.id: [_mapped("sp-1")], member.id: [_mapped("sp-2")]},
            find_by_page=BatchAnswers({
                ("spotify", "sp-1"): ["mb-new"],
                ("spotify", "sp-2"): ["mb-new"],
            }),
            get_artists=BatchAnswers({"mb-teed": TEED}),
        )

        result = await batch.enrich()

        assert batch.page_mbids == {lead.id: "mb-new", member.id: "mb-new"}
        assert batch.identities == [(lead.id, "mb-teed", "person")]
        assert batch.looked_at == {lead.id}
        assert result.unanswered == {member.id}


class TestByName:
    async def test_a_name_that_two_artists_have_identifies_neither(self):
        """Justice, Jungle and Tourist are several artists each."""
        artist = make_artist("Justice")
        batch = _Batch(
            artist,
            search_artists=BatchAnswers({
                "Justice": [
                    ArtistLookup("mb-1", "Justice"),
                    ArtistLookup("mb-2", "JUSTICE"),
                ]
            }),
        )

        result = await batch.enrich()

        assert batch.identities == []
        # That is an answer, so nobody asks again soon.
        assert batch.looked_at == {artist.id}
        assert (result.identified, result.unanswered) == (0, frozenset())

    async def test_only_the_exact_name_counts(self):
        """The hits of a batch are shared, and a near miss is no match."""
        aphex, caribou = make_artist("Aphex Twin"), make_artist("Caribou")
        hits = [
            ArtistLookup("mb-tribute", "Aphex Twin Tribute Band"),
            ArtistLookup("mb-aphex", "Aphex Twin"),
        ]
        batch = _Batch(
            aphex,
            caribou,
            search_artists=BatchAnswers({"Aphex Twin": hits, "Caribou": hits}),
        )

        _ = await batch.enrich()

        batch.provider.search_artists.assert_awaited_once_with([
            "Aphex Twin",
            "Caribou",
        ])
        assert batch.identities == [(aphex.id, "mb-aphex", None)]
        assert batch.looked_at == {aphex.id, caribou.id}

    async def test_a_name_that_is_only_symbols_matches_nothing(self):
        artist = make_artist("!!!")
        batch = _Batch(
            artist,
            search_artists=BatchAnswers({"!!!": [ArtistLookup("mb-1", "???")]}),
        )

        _ = await batch.enrich()

        assert batch.identities == []


class TestOutage:
    """An artist that MusicBrainz did not answer for stays due."""

    async def test_a_page_left_open_is_not_replaced_by_the_name(self):
        artist, pageless = make_artist("Caribou"), make_artist("TEED")
        batch = _Batch(
            artist,
            pageless,
            pages={artist.id: [_mapped("sp-1")]},
            find_by_page=BatchAnswers(unanswered=frozenset({("spotify", "sp-1")})),
            search_artists=BatchAnswers({"TEED": [TEED]}),
        )

        result = await batch.enrich()

        batch.provider.search_artists.assert_awaited_once_with(["TEED"])
        assert batch.identities == [(pageless.id, "mb-teed", "person")]
        assert batch.looked_at == {pageless.id}
        assert result.unanswered == {artist.id}

    @pytest.mark.parametrize(
        ("known", "pages", "is_outage"),
        [
            (BatchAnswers(unanswered=frozenset({"mb-teed"})), [], True),
            (BatchAnswers(), ["mb-teed"], False),
        ],
        ids=["no-answer", "not-in-the-search-yet"],
    )
    async def test_a_linked_artist_that_cannot_be_read_keeps_its_stored_aliases(
        self,
        known: BatchAnswers[str, ArtistLookup],
        pages: list[str],
        is_outage: bool,
    ):
        artist = make_artist("TEED")
        batch = _Batch(
            artist,
            pages={artist.id: [_mapped("sp-1")]},
            find_by_page=BatchAnswers({("spotify", "sp-1"): ["mb-teed"]}),
            get_artists=known,
        )

        result = await batch.enrich()

        batch.aliases.replace_aliases.assert_not_awaited()
        assert (batch.identities, batch.looked_at) == ([], set())
        # Without an answer the id can be an old one of a merged artist.
        assert list(batch.page_mbids.values()) == pages
        assert (result.unanswered, result.is_outage) == ({artist.id}, is_outage)

    async def test_an_identified_artist_without_an_answer_stays_due(self):
        artist = make_artist("TEED", mbid="mb-teed")
        batch = _Batch(
            artist, get_artists=BatchAnswers(unanswered=frozenset({"mb-teed"}))
        )

        result = await batch.enrich()

        assert batch.looked_at == set()
        assert result.unanswered == {artist.id}

    async def test_a_search_left_open_costs_only_its_own_artists(self):
        found, lost = make_artist("TEED"), make_artist("Lost")
        batch = _Batch(
            found,
            lost,
            search_artists=BatchAnswers({"TEED": [TEED]}, frozenset({"Lost"})),
        )

        result = await batch.enrich()

        assert batch.identities == [(found.id, "mb-teed", "person")]
        assert batch.looked_at == {found.id}
        assert (result.unanswered, result.is_outage) == ({lost.id}, False)


async def test_what_the_pages_found_is_saved_before_the_names_are_asked():
    """So a lookup that is cut off keeps what it has, and shows two pages as one."""
    linked, nameless = make_artist("TEED"), make_artist("Caribou")
    batch = _Batch(
        linked,
        nameless,
        pages={linked.id: [_mapped("sp-1")]},
        find_by_page=BatchAnswers({("spotify", "sp-1"): ["mb-teed"]}),
        get_artists=BatchAnswers({"mb-teed": TEED}),
    )
    batch.provider.search_artists.side_effect = TimeoutError
    timeline: list[str] = []
    record_calls(timeline, "write", batch.artists.set_identity)
    record_calls(timeline, "group", batch.groups.list_joinable)
    record_calls(timeline, "commit", batch.uow.commit_batch)

    with pytest.raises(TimeoutError):
        _ = await batch.enrich()

    assert timeline == ["commit", "write", "commit", "group", "commit"]
    assert batch.looked_at == {linked.id}


class TestWrite:
    async def test_nothing_is_read_or_written_while_musicbrainz_is_asked(self):
        artist = make_artist("TEED")
        batch = _Batch(artist, search_artists=BatchAnswers({"TEED": [TEED]}))
        timeline: list[str] = []
        record_calls(timeline, "read", batch.artists.get_owned)
        record_calls(timeline, "musicbrainz", batch.provider.search_artists)
        # The records are what two users share, so they are locked first.
        record_calls(
            timeline,
            "records",
            batch.records.upsert_records,
            batch.aliases.replace_aliases,
        )
        record_calls(
            timeline,
            "artists",
            batch.artists.lock,
            batch.artists.set_identity,
            batch.artists.mark_enriched,
        )
        record_calls(timeline, "commit", batch.uow.commit_batch, batch.uow.commit)

        _ = await batch.enrich()

        assert [event for event, _ in groupby(timeline)] == [
            "read",
            "commit",
            "musicbrainz",
            "records",
            "artists",
            "commit",
        ]

    async def test_two_artists_on_one_id_store_it_once_and_both_claim_it(self):
        first, second = make_artist("TEED"), make_artist(TEED.name)
        batch = _Batch(
            first,
            second,
            search_artists=BatchAnswers({"TEED": [TEED], TEED.name: [TEED]}),
        )

        _ = await batch.enrich()

        ((_, records),) = (c.args for c in batch.records.upsert_records.await_args_list)
        assert len(records) == 1
        # The database keeps the first claim.
        assert [claim["artist_id"] for claim in batch.claims] == [first.id, second.id]

    async def test_an_artist_that_is_gone_is_not_claimed(self):
        batch = _Batch(
            make_artist("TEED"), search_artists=BatchAnswers({"TEED": [TEED]})
        )
        batch.artists.lock.side_effect = AsyncMock(return_value=set())

        _ = await batch.enrich()

        assert batch.looked_at == set()
        assert batch.claims == []
