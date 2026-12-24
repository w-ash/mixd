"""Unit tests for the artist-enrichment operation.

Covers what the operation decides rather than what MusicBrainz says: which
candidates get looked up by MBID and which by name, when a name search is too
ambiguous to act on, what lands in the alias cache and the url-rel-seeded
mappings, how the run commits, and what a provider fault or a dry run does.
"""

import asyncio
from collections.abc import Collection, Mapping, Sequence
from itertools import groupby
from unittest.mock import AsyncMock
from uuid import UUID, uuid7

import pytest

from src.application.use_cases.enrich_artists import (
    EnrichArtistsCommand,
    EnrichArtistsUseCase,
)
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.entities.operations import OperationResult
from src.domain.entities.progress import NullProgressEmitter
from src.domain.exceptions import ServiceUnavailableError
from src.domain.matching.artist_enrichment import (
    ArtistAliasRecord,
    ArtistLookup,
    ArtistUrlRel,
)
from src.domain.repositories.mapping import MappingAssertion
from tests.fixtures import (
    TEST_USER_ID,
    make_artist,
    make_mock_artist_alias_repo,
    make_mock_artist_repo,
    make_mock_connector_record_repo,
    make_mock_uow,
)
from tests.fixtures.mocks import make_mock_artist_enrichment_provider, record_calls

MBID = "8b1f0f7f-0000-4000-8000-000000000001"


def make_lookup(**overrides) -> ArtistLookup:
    """A MusicBrainz statement with aliases and one Spotify id."""
    defaults = {
        "mbid": MBID,
        "name": "Totally Enormous Extinct Dinosaurs",
        "kind": "person",
        "disambiguation": "Orlando Higginbottom",
        "aliases": (ArtistAliasRecord(name="TEED", alias_type="Artist name"),),
        "url_rels": (
            ArtistUrlRel("spotify", "sp-1", "https://open.spotify.com/artist/sp-1"),
        ),
    }
    return ArtistLookup(**(defaults | overrides))


def make_connector_repo(
    *, artists: Sequence[Artist] = (), holders: Mapping[UUID, UUID] | None = None
) -> AsyncMock:
    """Artist connector repo fake: the first artist to map an id keeps it.

    ``holders`` are the mappings already stored, connector row id to artist
    id. ``artists`` are the ones a lookup by connector row id can name.
    """
    repo = make_mock_connector_record_repo()
    owner_of = dict(holders or {})
    by_id = {artist.id: artist for artist in artists}

    async def _claim(rows: Sequence[Mapping[str, object]]) -> MappingAssertion:
        created: list[UUID] = []
        held: dict[UUID, UUID] = {}
        for row in rows:
            row_id, artist_id = row["connector_artist_id"], row["artist_id"]
            if row_id not in owner_of:
                owner_of[row_id] = artist_id
                created.append(uuid7())
            elif owner_of[row_id] != artist_id:
                held[row_id] = owner_of[row_id]
        return MappingAssertion(created=tuple(created), held=held)

    async def _find(row_ids: Sequence[UUID], *, user_id: str) -> dict[UUID, Artist]:
        return {row_id: by_id[owner_of[row_id]] for row_id in row_ids}

    repo.claim_mappings.side_effect = _claim
    repo.find_owners_by_record_ids.side_effect = _find
    return repo


def upsert_returns(
    repo: AsyncMock,
    ids: dict[str, UUID] | None = None,
    existing: dict[str, ConnectorArtist] | None = None,
) -> None:
    """Echo each written batch back keyed by identifier, as the real ones do.

    ``ids`` pins the row id a given connector identifier comes back with, so a
    test can name the same id as already held.

    ``existing`` are rows the cache already holds. ``ensure_records``
    hands those back untouched — that is what insert-or-touch means — while
    ``upsert_records`` overwrites them, so only the former
    consults it.
    """
    pinned = ids or {}
    stored = existing or {}

    def _written(connector_name: str, artist: ConnectorArtist) -> ConnectorArtist:
        return ConnectorArtist(
            connector_name=connector_name,
            connector_artist_identifier=artist.connector_artist_identifier,
            name=artist.name,
            raw_metadata=artist.raw_metadata,
            id=pinned.get(artist.connector_artist_identifier, artist.id),
        )

    async def _upsert(connector_name: str, artists) -> dict[str, ConnectorArtist]:
        return {
            artist.connector_artist_identifier: _written(connector_name, artist)
            for artist in artists
        }

    async def _ensure(connector_name: str, artists) -> dict[str, ConnectorArtist]:
        return {
            artist.connector_artist_identifier: stored.get(
                artist.connector_artist_identifier
            )
            or _written(connector_name, artist)
            for artist in artists
        }

    repo.upsert_records.side_effect = _upsert
    repo.ensure_records.side_effect = _ensure


# "not given", as distinct from "the provider answers None".
UNSET = object()


def build(
    candidates,
    *,
    hits=None,
    lookup=UNSET,
    error=None,
    connector_repo=None,
    provider=None,
):
    """Wire a UoW, a fake provider and the repos one run needs.

    A search hit is re-read by MBID before anything is written, so ``lookup``
    defaults to the first hit: that is what MusicBrainz returns for the id the
    search just handed over, minus the relations only a lookup carries. A
    ``provider`` given whole replaces that canned one.
    """
    if provider is None:
        provider = AsyncMock()
        if lookup is UNSET:
            lookup = hits[0] if hits else None
        if error is not None:
            provider.search_artist.side_effect = error
            provider.lookup_artist.side_effect = error
        else:
            provider.search_artist.return_value = hits or []
            provider.lookup_artist.return_value = lookup

    artist_repo = make_mock_artist_repo(list_needing_enrichment=candidates)
    if connector_repo is None:
        connector_repo = make_connector_repo()
        upsert_returns(connector_repo)
    alias_repo = make_mock_artist_alias_repo(replace_aliases=2)
    uow = make_mock_uow(
        artist_repo=artist_repo,
        artist_connector_repo=connector_repo,
        artist_alias_repo=alias_repo,
        artist_enrichment_provider=provider,
    )
    return uow, provider, artist_repo, connector_repo, alias_repo


def identities_written(artist_repo) -> list[tuple[UUID, str, str | None]]:
    """Every identity the run wrote, as (artist id, MBID, kind)."""
    return [
        (identity.artist_id, identity.mbid, identity.kind)
        for call in artist_repo.set_identity.call_args_list
        for identity in call.args[0]
    ]


def command(**overrides) -> EnrichArtistsCommand:
    return EnrichArtistsCommand(user_id=TEST_USER_ID, **overrides)


class TestIdentification:
    async def test_an_anchored_artist_is_refreshed_through_its_mbid(self):
        artist = make_artist(name="TEED", mbid=MBID)
        uow, provider, artist_repo, _, _ = build([artist], lookup=make_lookup())

        result = await EnrichArtistsUseCase().execute(command(), uow)

        provider.search_artist.assert_not_awaited()
        provider.lookup_artist.assert_awaited_once_with(MBID)
        artist_repo.set_identity.assert_awaited_once()
        # Already identified: the run refreshed it, it did not identify it.
        assert result.result.summary_metrics.get("resolved") == 0
        assert result.result.summary_metrics.get("unresolved") == 0

    async def test_an_unanchored_artist_is_searched_by_name(self):
        artist = make_artist(name="Totally Enormous Extinct Dinosaurs")
        uow, provider, artist_repo, _, _ = build([artist], hits=[make_lookup()])

        result = await EnrichArtistsUseCase().execute(command(), uow)

        provider.search_artist.assert_awaited_once_with(artist.name)
        assert result.result.summary_metrics.get("resolved") == 1
        assert identities_written(artist_repo) == [(artist.id, MBID, "person")]

    async def test_an_alias_hit_identifies_the_artist(self):
        # Mixd holds the abbreviation; MusicBrainz states it as an alias.
        artist = make_artist(name="TEED")
        uow, _, artist_repo, _, _ = build([artist], hits=[make_lookup()])

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("resolved") == 1
        artist_repo.set_identity.assert_awaited_once()

    async def test_a_lookup_that_does_not_resolve_leaves_the_artist_touched(self):
        artist = make_artist(name="TEED", mbid=MBID)
        uow, _, artist_repo, _, _ = build([artist], lookup=None)

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("unresolved") == 1
        artist_repo.set_identity.assert_not_awaited()
        artist_repo.touch.assert_awaited_once_with([artist.id], user_id=TEST_USER_ID)


class TestAmbiguity:
    async def test_a_near_tie_leaves_the_artist_unidentified(self):
        # Two MusicBrainz artists both named "Justice" — the ranking between
        # them is arbitrary, so neither may claim the name.
        artist = make_artist(name="Justice")
        hits = [
            make_lookup(mbid="mb-1", name="Justice", aliases=(), url_rels=()),
            make_lookup(mbid="mb-2", name="Justice", aliases=(), url_rels=()),
        ]
        uow, _, artist_repo, connector_repo, _ = build([artist], hits=hits)

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("unresolved") == 1
        assert result.result.summary_metrics.get("resolved") == 0
        artist_repo.set_identity.assert_not_awaited()
        connector_repo.claim_mappings.assert_not_awaited()
        # Touched anyway: the run has to advance past a collision.
        artist_repo.touch.assert_awaited_once_with([artist.id], user_id=TEST_USER_ID)

    async def test_a_clear_winner_is_accepted_over_a_weaker_runner_up(self):
        artist = make_artist(name="Aphex Twin")
        hits = [
            make_lookup(mbid="mb-1", name="Aphex Twin", aliases=(), url_rels=()),
            make_lookup(
                mbid="mb-2", name="Aphex Twin Tribute Band", aliases=(), url_rels=()
            ),
        ]
        uow, _, _, _, _ = build([artist], hits=hits)

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("resolved") == 1

    async def test_an_empty_search_leaves_the_artist_unresolved(self):
        artist = make_artist(name="Nobody At All")
        uow, _, _, _, _ = build([artist], hits=[])

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("unresolved") == 1


class TestCachedRows:
    async def test_the_primary_name_is_written_as_a_primary_alias(self):
        artist = make_artist(name="TEED")
        uow, _, _, connector_repo, alias_repo = build([artist], hits=[make_lookup()])

        _ = await EnrichArtistsUseCase().execute(command(), uow)

        _, aliases = alias_repo.replace_aliases.call_args.args
        assert [(a.name, a.is_primary) for a in aliases] == [
            ("Totally Enormous Extinct Dinosaurs", True),
            ("TEED", False),
        ]
        mb_upsert = connector_repo.upsert_records.call_args_list[0]
        assert mb_upsert.args[0] == "musicbrainz"
        assert mb_upsert.args[1][0].raw_metadata["kind"] == "person"

    async def test_url_rels_seed_one_mapping_per_service(self):
        artist = make_artist(name="Aphex Twin")
        lookup = make_lookup(
            name="Aphex Twin",
            aliases=(),
            url_rels=(
                ArtistUrlRel("spotify", "sp-1", "https://open.spotify.com/artist/sp-1"),
                ArtistUrlRel("discogs", "1289", "https://www.discogs.com/artist/1289"),
                ArtistUrlRel("apple", "1234", "https://music.apple.com/us/artist/x"),
                ArtistUrlRel("tidal", "77", "https://tidal.com/artist/77"),
            ),
        )
        uow, _, _, connector_repo, _ = build([artist], hits=[lookup])

        result = await EnrichArtistsUseCase().execute(command(), uow)

        (rows,) = connector_repo.claim_mappings.call_args.args
        by_service = {row["connector_name"]: row for row in rows}
        assert set(by_service) == {
            "musicbrainz",
            "spotify",
            "discogs",
            "apple",
            "tidal",
        }
        assert by_service["musicbrainz"]["match_method"] == "mbid"
        assert all(
            by_service[service]["match_method"] == "mb_url_rel"
            for service in ("spotify", "discogs", "apple", "tidal")
        )
        # Id-tier evidence, the same band a direct connector id scores at.
        assert by_service["spotify"]["confidence"] == 100
        assert result.result.summary_metrics.get("mappings_seeded") == 5

    async def test_several_rels_for_one_service_are_all_kept(self):
        # Alias projects carry separate ids on one service and are linked,
        # never merged — the election decides which one the UI shows.
        artist = make_artist(name="Caribou")
        lookup = make_lookup(
            name="Caribou",
            aliases=(),
            url_rels=(
                ArtistUrlRel("spotify", "sp-1", "https://open.spotify.com/artist/sp-1"),
                ArtistUrlRel("spotify", "sp-2", "https://open.spotify.com/artist/sp-2"),
            ),
        )
        uow, _, _, connector_repo, _ = build([artist], hits=[lookup])

        _ = await EnrichArtistsUseCase().execute(command(), uow)

        (rows,) = connector_repo.claim_mappings.call_args.args
        assert sum(1 for row in rows if row["connector_name"] == "spotify") == 2


class TestBatching:
    async def test_the_run_commits_every_twenty_five_artists(self):
        artists = [make_artist(name=f"Artist {i}", id=uuid7()) for i in range(60)]
        uow, _, _, connector_repo, _ = build(artists, hits=[])

        _ = await EnrichArtistsUseCase().execute(command(), uow)

        # One to end the candidate read, two full windows, and the last ten.
        assert uow.commit_batch.await_count == 4
        assert connector_repo.claim_mappings.await_count == 0

    async def test_nothing_due_is_a_clean_empty_run(self):
        # The steady state: every artist is identified and fresh.
        uow, provider, _, connector_repo, _ = build([])

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("artists_processed") == 0
        assert not result.result.is_failure
        provider.search_artist.assert_not_awaited()
        connector_repo.claim_mappings.assert_not_awaited()


class Deadlock(Exception):
    sqlstate = "40P01"


class _Library:
    """A user's unidentified artists, and one run over them.

    The queue answers as the table does: a touched artist goes to the back, and
    is still due, because it has no MBID.
    """

    def __init__(self, count: int) -> None:
        self.names = [f"Artist {number}" for number in range(count)]
        self._due = {
            artist.id: artist
            for artist in (make_artist(name=name, id=uuid7()) for name in self.names)
        }
        self.uow, self.provider, self.repo, _, _ = build([], hits=[])
        self.repo.count_needing_enrichment.return_value = count
        self.repo.list_needing_enrichment.side_effect = self._list
        self.repo.touch.side_effect = self._touch
        self.emitter = AsyncMock(spec=NullProgressEmitter)
        self.emitter.start_operation.return_value = "op-1"

    async def _list(self, *, limit: int, excluding: Collection[UUID], **_) -> list:
        due = [a for a in self._due.values() if a.id not in excluding]
        return due[:limit]

    async def _touch(self, artist_ids: Sequence[UUID], *, user_id: str) -> int:
        for artist_id in artist_ids:
            self._due[artist_id] = self._due.pop(artist_id)
        return len(artist_ids)

    async def enrich(self, **overrides) -> OperationResult:
        ran = await EnrichArtistsUseCase().execute(
            command(**overrides), self.uow, self.emitter
        )
        return ran.result

    @property
    def searched(self) -> list[str]:
        return [call.args[0] for call in self.provider.search_artist.await_args_list]


class TestWholeLibrary:
    """One run works through everything that is due, and always ends."""

    async def test_a_run_goes_on_past_one_batch(self):
        library = _Library(1100)

        result = await library.enrich()

        assert library.searched == library.names
        assert result.summary_metrics.get("artists_processed") == 1100
        assert not result.is_failure

    async def test_progress_counts_toward_the_whole_library(self):
        library = _Library(510)

        _ = await library.enrich()

        (operation,) = library.emitter.start_operation.await_args.args
        assert operation.total_items == 510
        events = [c.args[0] for c in library.emitter.emit_progress.await_args_list]
        assert [(e.current, e.total) for e in events] == [
            (number, 510) for number in range(1, 511)
        ]

    async def test_a_limit_caps_the_run(self):
        library = _Library(1100)

        result = await library.enrich(limit=510)

        assert library.searched == library.names[:510]
        assert result.summary_metrics.get("artists_processed") == 510

    async def test_contention_leaves_windows_due_and_the_run_still_ends(self):
        library = _Library(600)
        library.repo.lock.side_effect = Deadlock

        _ = await library.enrich()

        assert library.searched == library.names
        library.repo.touch.assert_not_awaited()

    async def test_a_dry_run_sees_every_artist_once(self):
        library = _Library(600)

        _ = await library.enrich(dry_run=True)

        assert library.searched == library.names
        library.repo.touch.assert_not_awaited()

    async def test_an_outage_ends_the_run_and_is_the_first_issue(self):
        library = _Library(1100)
        library.provider.search_artist.side_effect = ServiceUnavailableError

        result = await library.enrich()

        assert library.searched == library.names[:500]
        first, *rest = result.resolution_failures
        assert first["artist"] == "500 artists"
        assert "stopped early" in str(first["reason"])
        # The rest are the artists it lost. Those past fifty are only counted.
        assert len(rest) == 49
        assert result.summary_metrics.get("errors") == 501
        # None is marked, so the next run asks about them first.
        marked = [c.args[0] for c in library.repo.touch.await_args_list]
        assert not any(marked)

    async def test_one_answer_in_a_batch_is_no_outage(self):
        """MusicBrainz answers a 503 now and then on a normal day."""
        library = _Library(1100)

        async def _busy(name: str) -> list[ArtistLookup]:
            if name not in {"Artist 7", "Artist 507"}:
                raise ServiceUnavailableError("HTTP 503")
            return []

        library.provider.search_artist.side_effect = _busy

        _ = await library.enrich()

        assert library.searched == library.names


def spotify_rel(identifier: str) -> ArtistUrlRel:
    return ArtistUrlRel(
        "spotify", identifier, f"https://open.spotify.com/artist/{identifier}"
    )


def discogs_rel(identifier: str) -> ArtistUrlRel:
    return ArtistUrlRel(
        "discogs", identifier, f"https://www.discogs.com/artist/{identifier}"
    )


def lookup_of(name: str) -> ArtistLookup:
    """The one MusicBrainz artist with exactly this name."""
    return make_lookup(
        mbid=f"mb-{name}", name=name, aliases=(), url_rels=(spotify_rel(f"sp-{name}"),)
    )


def provider_knowing(lookups: Sequence[ArtistLookup]) -> AsyncMock:
    """A provider that finds each of these by its name and by its MBID."""
    provider = make_mock_artist_enrichment_provider()
    by_name = {lookup.name: lookup for lookup in lookups}
    by_mbid = {lookup.mbid: lookup for lookup in lookups}

    async def _search(name: str) -> list[ArtistLookup]:
        return [by_name[name]] if name in by_name else []

    async def _lookup(mbid: str) -> ArtistLookup | None:
        return by_mbid.get(mbid)

    provider.search_artist.side_effect = _search
    provider.lookup_artist.side_effect = _lookup
    return provider


class TestWindowWrites:
    """A window's writes land together, after its last MusicBrainz answer."""

    async def test_no_provider_call_falls_between_a_first_write_and_its_commit(self):
        artists = [make_artist(name=f"Artist {i}", id=uuid7()) for i in range(30)]
        # Every third artist is unknown, so a window also has artists to touch.
        provider = provider_knowing([
            lookup_of(artist.name) for i, artist in enumerate(artists) if i % 3
        ])
        uow, _, artist_repo, connector_repo, alias_repo = build(
            artists, provider=provider
        )
        timeline: list[str] = []

        record_calls(
            timeline, "provider", provider.search_artist, provider.lookup_artist
        )
        record_calls(
            timeline,
            "write",
            connector_repo.upsert_records,
            connector_repo.ensure_records,
            connector_repo.claim_mappings,
            alias_repo.replace_aliases,
            artist_repo.touch,
            artist_repo.set_identity,
        )
        record_calls(timeline, "commit", uow.commit_batch)

        _ = await EnrichArtistsUseCase().execute(command(), uow)

        # The first commit ends the candidate read, so no transaction is open
        # during the lookups; each later one lands a window.
        assert [event for event, _ in groupby(timeline)] == [
            "commit",
            *["provider", "write", "commit"] * 2,
        ]

    async def test_a_window_writes_each_table_once_in_one_order(self):
        # MusicBrainz states Spotify first; the run writes services by name.
        first, second, unknown = (
            make_artist(name=name, id=uuid7())
            for name in ("Caribou", "Four Tet", "Nobody")
        )
        provider = provider_knowing([
            make_lookup(
                mbid="mb-1",
                name="Caribou",
                aliases=(),
                url_rels=(spotify_rel("sp-1"), discogs_rel("d-1")),
            ),
            make_lookup(
                mbid="mb-2",
                name="Four Tet",
                aliases=(),
                url_rels=(spotify_rel("sp-2"), discogs_rel("d-2")),
            ),
        ])
        uow, _, artist_repo, connector_repo, alias_repo = build(
            [first, second, unknown], provider=provider
        )

        _ = await EnrichArtistsUseCase().execute(command(), uow)

        assert [
            (call.args[0], {r.connector_artist_identifier for r in call.args[1]})
            for call in (
                *connector_repo.upsert_records.call_args_list,
                *connector_repo.ensure_records.call_args_list,
            )
        ] == [
            ("musicbrainz", {"mb-1", "mb-2"}),
            ("discogs", {"d-1", "d-2"}),
            ("spotify", {"sp-1", "sp-2"}),
        ]
        ((_, aliases),) = (c.args for c in alias_repo.replace_aliases.call_args_list)
        assert [alias.name for alias in aliases] == ["Caribou", "Four Tet"]
        artist_repo.set_identity.assert_awaited_once()
        assert identities_written(artist_repo) == [
            (first.id, "mb-1", "person"),
            (second.id, "mb-2", "person"),
        ]
        artist_repo.touch.assert_awaited_once_with([unknown.id], user_id=TEST_USER_ID)
        ((claims,),) = (c.args for c in connector_repo.claim_mappings.call_args_list)
        assert [(row["artist_id"], row["connector_name"]) for row in claims] == [
            (first.id, "musicbrainz"),
            (first.id, "spotify"),
            (first.id, "discogs"),
            (second.id, "musicbrainz"),
            (second.id, "spotify"),
            (second.id, "discogs"),
        ]

    async def test_a_window_locks_the_records_then_all_its_artists(self):
        """The order an import takes them in: the other way round, they deadlock."""
        known, unknown = make_artist(name="Caribou"), make_artist(name="Nobody")
        uow, _, artist_repo, connector_repo, alias_repo = build(
            [unknown, known], provider=provider_knowing([lookup_of("Caribou")])
        )
        timeline: list[str] = []
        record_calls(
            timeline,
            "records",
            connector_repo.upsert_records,
            connector_repo.ensure_records,
            alias_repo.replace_aliases,
        )
        record_calls(timeline, "lock", artist_repo.lock)
        record_calls(timeline, "artists", artist_repo.touch, artist_repo.set_identity)

        _ = await EnrichArtistsUseCase().execute(command(), uow)

        assert [event for event, _ in groupby(timeline)] == [
            "records",
            "lock",
            "artists",
        ]
        artist_repo.lock.assert_awaited_once_with(
            [known.id, unknown.id], user_id=TEST_USER_ID
        )

    async def test_the_first_artist_to_name_a_shared_id_describes_its_record(self):
        # Both spellings are one MusicBrainz artist with one Spotify id.
        first = make_artist(name="Totally Enormous Extinct Dinosaurs", id=uuid7())
        second = make_artist(name="TEED", id=uuid7())
        repo = make_connector_repo(artists=[first, second])
        upsert_returns(repo, {MBID: uuid7(), "sp-1": uuid7()})
        uow, _, _, connector_repo, _ = build(
            [first, second], hits=[make_lookup()], connector_repo=repo
        )

        result = await EnrichArtistsUseCase().execute(command(), uow)

        ((_, records),) = (c.args for c in connector_repo.ensure_records.call_args_list)
        assert [record.name for record in records] == [
            "Totally Enormous Extinct Dinosaurs"
        ]
        # Two aliases per artist, though both artists share one record's rows.
        assert result.result.summary_metrics.get("aliases_written") == 4

    async def test_a_cancelled_run_keeps_the_windows_it_committed(self):
        artists = [make_artist(name=f"Artist {i}", id=uuid7()) for i in range(30)]
        provider = provider_knowing([])
        search = provider.search_artist.side_effect

        async def _cancelled_on_the_27th(name: str) -> list[ArtistLookup]:
            if name == "Artist 26":
                raise asyncio.CancelledError
            return await search(name)

        provider.search_artist.side_effect = _cancelled_on_the_27th
        uow, _, artist_repo, _, _ = build(artists, provider=provider)

        with pytest.raises(asyncio.CancelledError):
            _ = await EnrichArtistsUseCase().execute(command(), uow)

        # The 26th artist was looked up too, but its window never closed.
        artist_repo.touch.assert_awaited_once_with(
            [artist.id for artist in artists[:25]], user_id=TEST_USER_ID
        )
        # One to end the candidate read, one for the window that closed.
        assert uow.commit_batch.await_count == 2


class TestFailures:
    async def test_a_provider_fault_is_recorded_and_the_run_continues(self):
        artists = [make_artist(name="Boom"), make_artist(name="TEED")]
        provider = AsyncMock()
        provider.search_artist.side_effect = [
            RuntimeError("musicbrainz unreachable"),
            [make_lookup()],
        ]
        provider.lookup_artist.return_value = make_lookup()
        connector_repo = make_connector_repo()
        upsert_returns(connector_repo)
        uow = make_mock_uow(
            artist_repo=make_mock_artist_repo(list_needing_enrichment=artists),
            artist_connector_repo=connector_repo,
            artist_alias_repo=make_mock_artist_alias_repo(replace_aliases=2),
            artist_enrichment_provider=provider,
        )

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("artists_processed") == 2
        assert result.result.summary_metrics.get("resolved") == 1
        assert result.result.summary_metrics.get("unresolved") == 1
        assert result.result.is_failure
        assert result.result.is_partial_failure
        (issue,) = result.result.resolution_failures
        assert issue["artist"] == "Boom"
        assert "musicbrainz unreachable" in str(issue["reason"])


class TestDryRun:
    async def test_a_dry_run_looks_up_and_writes_nothing(self):
        artist = make_artist(name="TEED")
        uow, provider, artist_repo, connector_repo, alias_repo = build(
            [artist], hits=[make_lookup()]
        )

        result = await EnrichArtistsUseCase().execute(command(dry_run=True), uow)

        provider.search_artist.assert_awaited_once()
        artist_repo.set_identity.assert_not_awaited()
        artist_repo.touch.assert_not_awaited()
        connector_repo.upsert_records.assert_not_awaited()
        connector_repo.ensure_records.assert_not_awaited()
        connector_repo.claim_mappings.assert_not_awaited()
        alias_repo.replace_aliases.assert_not_awaited()

        assert result.result.summary_metrics.get("resolved") == 1
        assert result.result.summary_metrics.get("aliases_written") == 2
        assert result.result.summary_metrics.get("mappings_seeded") == 2
        assert result.result.metadata["dry_run"] is True


class TestFirstPassSeeding:
    """A name-identified artist gets its ids on the run that identified it."""

    async def test_a_search_hit_is_re_read_by_mbid_before_anything_is_written(self):
        # What MusicBrainz' /artist?query= actually returns: no relations.
        hit = make_lookup(url_rels=())
        full = make_lookup(
            url_rels=(
                ArtistUrlRel("spotify", "sp-1", "https://open.spotify.com/artist/sp-1"),
                ArtistUrlRel("discogs", "1289", "https://www.discogs.com/artist/1289"),
            )
        )
        artist = make_artist(name="TEED")
        uow, provider, _, connector_repo, _ = build([artist], hits=[hit], lookup=full)

        result = await EnrichArtistsUseCase().execute(command(), uow)

        provider.lookup_artist.assert_awaited_once_with(MBID)
        (rows,) = connector_repo.claim_mappings.call_args.args
        assert {row["connector_name"] for row in rows} == {
            "musicbrainz",
            "spotify",
            "discogs",
        }
        assert result.result.summary_metrics.get("mappings_seeded") == 3

    async def test_the_search_hit_carries_the_artist_when_the_re_read_fails(self):
        artist = make_artist(name="TEED")
        hit = make_lookup(url_rels=())
        uow, _, artist_repo, connector_repo, _ = build([artist], hits=[hit])
        uow.get_artist_enrichment_provider.return_value.lookup_artist.side_effect = (
            RuntimeError("musicbrainz 503")
        )

        result = await EnrichArtistsUseCase().execute(command(), uow)

        # Identified on the hit's own aliases; the ids wait for the next pass.
        assert result.result.summary_metrics.get("resolved") == 1
        artist_repo.set_identity.assert_awaited_once()
        (rows,) = connector_repo.claim_mappings.call_args.args
        assert {row["connector_name"] for row in rows} == {"musicbrainz"}
        (issue,) = result.result.resolution_failures
        assert "lookup after search" in str(issue["reason"])


class TestRefusedClaims:
    """An id another artist holds is reported against the artist refused it."""

    async def test_an_id_this_artist_already_maps_is_not_counted(self):
        artist = make_artist(name="TEED")
        sp_row_id = uuid7()
        repo = make_connector_repo(holders={sp_row_id: artist.id})
        upsert_returns(repo, {"sp-1": sp_row_id})
        uow, _, _, connector_repo, _ = build(
            [artist], hits=[make_lookup()], connector_repo=repo
        )

        result = await EnrichArtistsUseCase().execute(command(), uow)

        assert result.result.summary_metrics.get("mappings_seeded") == 1
        assert not result.result.resolution_failures
        # Nothing was refused, so there is no holder to look up.
        connector_repo.find_owners_by_record_ids.assert_not_awaited()

    async def test_a_refused_id_is_reported_and_its_sibling_is_mapped(self):
        artist = make_artist(name="TEED")
        other = make_artist(name="Orlando Higginbottom")
        taken, free = uuid7(), uuid7()
        repo = make_connector_repo(artists=[other], holders={taken: other.id})
        upsert_returns(repo, {"sp-1": taken, "sp-2": free})
        lookup = make_lookup(
            url_rels=(
                ArtistUrlRel("spotify", "sp-1", "https://open.spotify.com/artist/sp-1"),
                ArtistUrlRel("spotify", "sp-2", "https://open.spotify.com/artist/sp-2"),
            )
        )
        uow, _, _, connector_repo, _ = build(
            [artist], hits=[lookup], connector_repo=repo
        )

        result = await EnrichArtistsUseCase().execute(command(), uow)

        (issue,) = result.result.resolution_failures
        assert issue == {
            "artist": "TEED",
            "reason": "spotify id sp-1 already maps to Orlando Higginbottom — "
            "mapping left as is",
        }
        # The MusicBrainz anchor and the free Spotify id.
        assert result.result.summary_metrics.get("mappings_seeded") == 2
        # A contested Spotify id is not a shared MBID.
        assert result.result.summary_metrics.get("shared_mbid") == 0

    async def test_a_second_artist_on_one_mbid_is_reported_not_mapped(self):
        # The same act imported from two services and never merged by name.
        first = make_artist(name="Totally Enormous Extinct Dinosaurs")
        second = make_artist(name="TEED")
        repo = make_connector_repo(artists=[first, second])
        upsert_returns(repo, {MBID: uuid7()})
        uow, _, artist_repo, _, _ = build(
            [first, second], hits=[make_lookup(url_rels=())], connector_repo=repo
        )

        result = await EnrichArtistsUseCase().execute(command(), uow)

        # The MBID is a reference, not a key: both artists still carry it.
        assert {
            artist_id: mbid for artist_id, mbid, _ in identities_written(artist_repo)
        } == {first.id: MBID, second.id: MBID}
        assert result.result.summary_metrics.get("mappings_seeded") == 1
        assert result.result.summary_metrics.get("shared_mbid") == 1
        # The issue names the artist refused, never the one that holds the id.
        (issue,) = result.result.resolution_failures
        assert issue["artist"] == "TEED"
        assert "Totally Enormous Extinct Dinosaurs" in str(issue["reason"])


class TestSharedConnectorRows:
    """``connector_artists`` is global — a rel may add a row, never rewrite one."""

    async def test_a_rel_never_overwrites_the_services_own_record(self):
        artist = make_artist(name="TEED")
        # What an import wrote from Spotify's own payload.
        sp_row = ConnectorArtist(
            connector_name="spotify",
            connector_artist_identifier="sp-1",
            name="Totally Enormous Extinct Dinosaurs",
            raw_metadata={"genres": ["indietronica"], "popularity": 57},
            id=uuid7(),
        )
        repo = make_connector_repo()
        upsert_returns(repo, existing={"sp-1": sp_row})
        uow, _, _, connector_repo, _ = build(
            [artist], hits=[make_lookup()], connector_repo=repo
        )

        _ = await EnrichArtistsUseCase().execute(command(), uow)

        # Insert-or-touch for the rel; full overwrite only where MusicBrainz'
        # own payload is the thing being written.
        assert [
            call.args[0] for call in connector_repo.ensure_records.call_args_list
        ] == ["spotify"]
        assert [
            call.args[0] for call in connector_repo.upsert_records.call_args_list
        ] == ["musicbrainz"]
        # The kept row is the one the mapping names.
        (rows,) = connector_repo.claim_mappings.call_args.args
        spotify_row = next(row for row in rows if row["connector_name"] == "spotify")
        assert spotify_row["connector_artist_id"] == sp_row.id
