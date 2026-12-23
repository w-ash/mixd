"""Artist enrichment against the real artist tables.

What a unit test cannot show: that one MusicBrainz statement lands as an
identity on ``artists``, rows in ``artist_aliases``, connector records and
mappings for two services, and ``entity_kind='artist'`` resolution events —
and that running the same pass again changes nothing, because the artist is
no longer a candidate.
"""

from uuid import uuid7

from sqlalchemy import func, select

from src.application.use_cases.enrich_artists import (
    EnrichArtistsCommand,
    EnrichArtistsUseCase,
)
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.matching.artist_enrichment import (
    ArtistAliasRecord,
    ArtistLookup,
    ArtistUrlRel,
)
from src.domain.repositories.artist import ArtistIdentity
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistAlias,
    DBArtistMapping,
    DBConnectorArtist,
    DBResolutionEvent,
)
from src.infrastructure.persistence.repositories._shared.mapping import (
    MappingRepository,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures.tenants import TEST_USER_ID

MBID = "d2f1f4f0-0000-4000-8000-00000000abcd"


class FakeEnrichmentProvider:
    """Canned MusicBrainz answers, and a record of what was asked."""

    def __init__(self, lookup: ArtistLookup | None) -> None:
        self.lookup = lookup
        self.searches: list[str] = []
        self.lookups: list[str] = []

    async def search_artist(self, name: str) -> list[ArtistLookup]:
        self.searches.append(name)
        return [self.lookup] if self.lookup else []

    async def lookup_artist(self, mbid: str) -> ArtistLookup | None:
        self.lookups.append(mbid)
        return self.lookup


def make_lookup() -> ArtistLookup:
    return ArtistLookup(
        mbid=MBID,
        name="Totally Enormous Extinct Dinosaurs",
        kind="person",
        disambiguation="Orlando Higginbottom",
        aliases=(
            ArtistAliasRecord(name="TEED", alias_type="Artist name", locale="en"),
        ),
        url_rels=(
            ArtistUrlRel("spotify", "sp-teed", "https://open.spotify.com/artist/x"),
        ),
    )


async def seed_artist(db_session, user_id: str, name: str) -> Artist:
    """Persist one canonical artist with no identity yet."""
    repo = get_unit_of_work(db_session).get_artist_repository()
    (saved,) = await repo.save_artists([Artist(name=name, user_id=user_id)])
    return saved


async def count(db_session, model, *criteria) -> int:
    result = await db_session.execute(
        select(func.count()).select_from(model).where(*criteria)
    )
    return result.scalar_one()


class TestEnrichmentRoundTrip:
    async def test_one_lookup_writes_identity_aliases_and_two_services(
        self, db_session
    ):
        user_id = TEST_USER_ID
        artist = await seed_artist(db_session, user_id, "TEED")
        provider = FakeEnrichmentProvider(make_lookup())

        result = await EnrichArtistsUseCase(provider=provider).execute(
            EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session)
        )

        assert result.result.summary_metrics.get("resolved") == 1
        assert provider.searches == ["TEED"]
        # The search names the MBID; only the lookup carries the url-rels the
        # Spotify mapping below is seeded from, so it happens on this pass.
        assert provider.lookups == [MBID]

        stored = await db_session.get(DBArtist, artist.id)
        assert stored is not None
        assert stored.mbid == MBID
        assert stored.kind == "person"

        # Primary name plus the stated alias.
        aliases = await db_session.execute(
            select(DBArtistAlias.name, DBArtistAlias.is_primary)
            .join(
                DBConnectorArtist,
                DBConnectorArtist.id == DBArtistAlias.connector_artist_id,
            )
            .where(DBConnectorArtist.connector_artist_identifier == MBID)
        )
        assert set(aliases) == {
            ("Totally Enormous Extinct Dinosaurs", True),
            ("TEED", False),
        }

        connector_rows = await db_session.execute(
            select(
                DBConnectorArtist.connector_name,
                DBConnectorArtist.connector_artist_identifier,
            ).where(
                DBConnectorArtist.connector_artist_identifier.in_([MBID, "sp-teed"])
            )
        )
        assert set(connector_rows) == {
            ("musicbrainz", MBID),
            ("spotify", "sp-teed"),
        }

        mappings = await db_session.execute(
            select(
                DBArtistMapping.connector_name,
                DBArtistMapping.match_method,
                DBArtistMapping.is_primary,
            ).where(DBArtistMapping.user_id == user_id)
        )
        assert set(mappings) == {
            ("musicbrainz", "mbid", True),
            ("spotify", "mb_url_rel", True),
        }

        assert (
            await count(
                db_session,
                DBResolutionEvent,
                DBResolutionEvent.user_id == user_id,
                DBResolutionEvent.entity_kind == "artist",
            )
            == 2
        )

    async def test_a_second_run_is_a_no_op(self, db_session):
        user_id = TEST_USER_ID
        _ = await seed_artist(db_session, user_id, "TEED")
        provider = FakeEnrichmentProvider(make_lookup())
        command = EnrichArtistsCommand(user_id=user_id)

        first = await EnrichArtistsUseCase(provider=provider).execute(
            command, get_unit_of_work(db_session)
        )
        mappings_after_first = await count(
            db_session, DBArtistMapping, DBArtistMapping.user_id == user_id
        )

        second = await EnrichArtistsUseCase(provider=provider).execute(
            command, get_unit_of_work(db_session)
        )

        assert first.result.summary_metrics.get("artists_processed") == 1
        # Identified and freshly touched, so no longer a candidate.
        assert second.result.summary_metrics.get("artists_processed") == 0
        assert second.result.summary_metrics.get("mappings_seeded") == 0
        assert (
            await count(db_session, DBArtistMapping, DBArtistMapping.user_id == user_id)
            == mappings_after_first
        )

    async def test_a_collision_leaves_the_artist_unidentified_but_touched(
        self, db_session
    ):
        user_id = TEST_USER_ID
        artist = await seed_artist(db_session, user_id, "Justice")

        class Colliding(FakeEnrichmentProvider):
            async def search_artist(self, name: str) -> list[ArtistLookup]:
                self.searches.append(name)
                return [
                    ArtistLookup(mbid="mb-1", name="Justice"),
                    ArtistLookup(mbid="mb-2", name="Justice"),
                ]

        before = (await db_session.get(DBArtist, artist.id)).updated_at

        result = await EnrichArtistsUseCase(provider=Colliding(None)).execute(
            EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session)
        )

        assert result.result.summary_metrics.get("unresolved") == 1
        stored = await db_session.get(DBArtist, artist.id)
        await db_session.refresh(stored)
        assert stored.mbid is None
        assert stored.updated_at > before
        assert (
            await count(db_session, DBArtistMapping, DBArtistMapping.user_id == user_id)
            == 0
        )


class KnowsEveryArtist(FakeEnrichmentProvider):
    """One MusicBrainz artist, with one Spotify id, per name asked for."""

    def __init__(self) -> None:
        super().__init__(None)

    def _lookup_of(self, name: str) -> ArtistLookup:
        return ArtistLookup(
            mbid=f"mb-{name}",
            name=name,
            url_rels=(ArtistUrlRel("spotify", f"sp-{name}", "https://x"),),
        )

    async def search_artist(self, name: str) -> list[ArtistLookup]:
        self.searches.append(name)
        return [self._lookup_of(name)]

    async def lookup_artist(self, mbid: str) -> ArtistLookup:
        self.lookups.append(mbid)
        return self._lookup_of(mbid.removeprefix("mb-"))


class TestWindows:
    async def test_a_window_costs_the_same_statements_for_one_artist_or_many(
        self, db_session, captured_sql
    ):
        async def statements_for(artists: int) -> int:
            user_id = f"enrich-{uuid7()}"
            for i in range(artists):
                _ = await seed_artist(db_session, user_id, f"{user_id}-{i}")
            captured_sql.clear()
            _ = await EnrichArtistsUseCase(provider=KnowsEveryArtist()).execute(
                EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session)
            )
            return len(captured_sql)

        assert await statements_for(1) == await statements_for(5)

    async def test_a_window_that_fails_to_write_is_reported_and_done_by_a_rerun(
        self, db_session, monkeypatch
    ):
        user_id = f"enrich-{uuid7()}"
        artists = [
            await seed_artist(db_session, user_id, f"{user_id}-{i:02}")
            for i in range(27)
        ]
        await db_session.commit()
        real_claim = MappingRepository.claim_mappings
        windows = 0

        async def _fails_on_the_second_window(self, rows):
            nonlocal windows
            windows += 1
            if windows == 2:
                raise ConnectionError("database went away")
            return await real_claim(self, rows)

        with monkeypatch.context() as patched:
            patched.setattr(
                MappingRepository, "claim_mappings", _fails_on_the_second_window
            )
            failed = await EnrichArtistsUseCase(provider=KnowsEveryArtist()).execute(
                EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session)
            )

        assert failed.result.summary_metrics.get("resolved") == 25
        (issue,) = failed.result.resolution_failures
        assert issue["artist"] == "2 artists"
        assert "database went away" in str(issue["reason"])

        # The second window's identities were written before its claim failed.
        identified = select(DBArtist.name).where(
            DBArtist.user_id == user_id, DBArtist.mbid.is_not(None)
        )
        assert set((await db_session.execute(identified)).scalars()) == {
            artist.name for artist in artists[:25]
        }

        rerun = KnowsEveryArtist()
        _ = await EnrichArtistsUseCase(provider=rerun).execute(
            EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session)
        )

        assert rerun.searches == [artist.name for artist in artists[25:]]
        assert (
            await count(db_session, DBArtistMapping, DBArtistMapping.user_id == user_id)
            == 54
        )


class TestExistingMappingsSurvive:
    """What the import path wrote outranks what a url-rel infers."""

    async def seed_spotify_mapping(self, db_session, artist: Artist) -> None:
        """Give an artist the ``direct`` Spotify mapping an import would write."""
        connectors = get_unit_of_work(db_session).get_artist_connector_repository()
        stored = await connectors.upsert_records(
            "spotify",
            [
                ConnectorArtist(
                    connector_name="spotify",
                    connector_artist_identifier="sp-teed",
                    name=artist.name,
                )
            ],
        )
        _ = await connectors.claim_mappings([
            {
                "user_id": artist.user_id,
                "artist_id": artist.id,
                "connector_artist_id": stored["sp-teed"].id,
                "connector_name": "spotify",
                "match_method": "direct",
                "confidence": 100,
                "confidence_evidence": None,
            }
        ])
        await db_session.commit()

    async def spotify_mapping(self, db_session, user_id: str):
        result = await db_session.execute(
            select(
                DBArtistMapping.artist_id,
                DBArtistMapping.match_method,
            ).where(
                DBArtistMapping.user_id == user_id,
                DBArtistMapping.connector_name == "spotify",
            )
        )
        return result.all()

    async def test_a_direct_mapping_is_not_downgraded_by_the_rel_that_repeats_it(
        self, db_session
    ):
        user_id = TEST_USER_ID
        artist = await seed_artist(db_session, user_id, "TEED")
        await self.seed_spotify_mapping(db_session, artist)

        result = await EnrichArtistsUseCase(
            provider=FakeEnrichmentProvider(make_lookup())
        ).execute(EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session))

        assert result.result.summary_metrics.get("resolved") == 1
        # Still the import's own word for it, on the same artist.
        assert await self.spotify_mapping(db_session, user_id) == [
            (artist.id, "direct")
        ]
        # Only the MusicBrainz anchor was seeded this run.
        assert result.result.summary_metrics.get("mappings_seeded") == 1
        assert not result.result.resolution_failures

    async def test_a_rel_claiming_another_artists_id_is_reported_not_re_pointed(
        self, db_session
    ):
        user_id = TEST_USER_ID
        owner = await seed_artist(db_session, user_id, "Orlando Higginbottom")
        await self.seed_spotify_mapping(db_session, owner)
        # Identified already, so the run below only has the claimant to do.
        await (
            get_unit_of_work(db_session)
            .get_artist_repository()
            .set_identity(
                [ArtistIdentity(owner.id, "mb-owner", "person")], user_id=user_id
            )
        )
        await db_session.commit()
        claimant = await seed_artist(db_session, user_id, "TEED")

        result = await EnrichArtistsUseCase(
            provider=FakeEnrichmentProvider(make_lookup())
        ).execute(EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session))

        assert result.result.summary_metrics.get("resolved") == 1
        # The Spotify id stays where it was; the claimant gets no Spotify row.
        assert await self.spotify_mapping(db_session, user_id) == [(owner.id, "direct")]
        (issue,) = result.result.resolution_failures
        assert issue["artist"] == "TEED"
        assert "Orlando Higginbottom" in str(issue["reason"])
        stored = await db_session.get(DBArtist, claimant.id)
        assert stored.mbid == MBID


class TestSharedMbid:
    """Two canonical artists resolving to one MBID.

    Real: the same act imported from two services and never merged by name, or
    a MusicBrainz merge behind an id Mixd already holds. Both keep the
    identity — ``artists.mbid`` is a reference — and only one holds the
    mapping, because ``artist_mappings`` is keyed live on the connector row.
    """

    async def test_both_carry_the_mbid_but_only_one_maps_it(self, db_session):
        user_id = TEST_USER_ID
        # One is the lookup's primary name, the other its stated alias.
        first = await seed_artist(
            db_session, user_id, "Totally Enormous Extinct Dinosaurs"
        )
        second = await seed_artist(db_session, user_id, "TEED")
        lookup = ArtistLookup(
            mbid=MBID,
            name="Totally Enormous Extinct Dinosaurs",
            kind="person",
            aliases=(ArtistAliasRecord(name="TEED", alias_type="Artist name"),),
        )
        provider = FakeEnrichmentProvider(lookup)

        result = await EnrichArtistsUseCase(provider=provider).execute(
            EnrichArtistsCommand(user_id=user_id), get_unit_of_work(db_session)
        )

        assert result.result.summary_metrics.get("resolved") == 2
        assert result.result.summary_metrics.get("shared_mbid") == 1
        assert result.result.summary_metrics.get("mappings_seeded") == 1
        assert (
            await count(db_session, DBArtistMapping, DBArtistMapping.user_id == user_id)
            == 1
        )
        for artist in (first, second):
            stored = await db_session.get(DBArtist, artist.id)
            await db_session.refresh(stored)
            assert stored.mbid == MBID
        (issue,) = result.result.resolution_failures
        assert "already maps to" in str(issue["reason"])

        # Re-reading both changes nothing: the holder is stamped, the other is
        # reported again, and the mapping never changes hands.
        rerun = await EnrichArtistsUseCase(provider=provider).execute(
            EnrichArtistsCommand(user_id=user_id, refresh_older_than_days=0),
            get_unit_of_work(db_session),
        )

        assert rerun.result.summary_metrics.get("artists_processed") == 2
        assert rerun.result.summary_metrics.get("mappings_seeded") == 0
        assert (
            await count(db_session, DBArtistMapping, DBArtistMapping.user_id == user_id)
            == 1
        )
