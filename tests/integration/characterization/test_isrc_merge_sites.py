"""Characterization tests for ISRC merge sites (FM2a, FM3b) — now FLIPPED.

These originally pinned the CURRENT (buggy) behavior: save_track's ISRC-keyed
upsert silently replaced the existing canonical's metadata, the Last.fm
enrichment re-save INSERTed a duplicate canonical, and the cross-discovery
ISRC collision path left the recording split across canonicals. All three are
fixed by the ISRC guard at merge sites + reuse-before-create (v0.8.18 epic 3),
so the assertions here now document the corrected behavior.

See docs/backlog/identity-resolution-design-space.md §4 (tests 6, 7).
"""

from unittest.mock import AsyncMock, MagicMock

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.services.track_resolution import TrackResolutionService
from src.domain.entities import (
    ArtistCredit,
    ConnectorArtistCredit,
    ConnectorTrack,
    Track,
)
from src.infrastructure.connectors.lastfm.inward_resolver import LastfmInwardResolver
from src.infrastructure.connectors.spotify.cross_discovery import (
    SpotifyCrossDiscoveryProvider,
)
from src.infrastructure.persistence.database.models import (
    DBConnectorTrack,
    DBTrack,
    DBTrackMapping,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID


class TestSaveTrackIsrcGuard:
    """FLIPPED characterization (FM2a, fixed by ISRC guard at merge sites),
    retargeted at the resolution service (v0.12.0.2): the original pin
    recorded save_track's ISRC-keyed upsert silently replacing the owner's
    title/album/duration on a suspect (15s-off) collision. The upsert ladder
    is gone — ``save_track`` only persists — and the ISRC decision lives in
    ``TrackResolutionService`` via the domain planner: a suspect collision
    never claims the contested ISRC (the incoming track becomes a distinct
    canonical with isrc NULL, the owner untouched), and a non-suspect
    collision reuses the owner rather than overwriting it — only a column
    the owner has no value for is filled from the payload.
    """

    async def test_suspect_isrc_collision_defers_instead_of_clobbering(
        self, db_session: AsyncSession
    ):
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()

        original = await track_repo.save_track(
            Track(
                id=None,
                title="Gold Rush",
                artists=[ArtistCredit(credited_name="Neon Priest")],
                album="Debut",
                duration_ms=200_000,
                isrc="USNP12400001",
                user_id=TEST_USER_ID,
            )
        )

        # 15s longer than the original: above the 10s suspect threshold.
        (returned,) = await TrackResolutionService().ingest(
            "spotify",
            [
                ConnectorTrack(
                    connector_name="spotify",
                    connector_track_identifier="sp_gold_rush_remaster",
                    title="Gold Rush (2024 Remaster)",
                    artists=[ConnectorArtistCredit(credited_name="Neon Priest")],
                    album="Remaster Compilation",
                    duration_ms=215_000,
                    isrc="USNP12400001",
                    album_identifier=None,
                )
            ],
            uow,
            user_id=TEST_USER_ID,
        )

        # A distinct canonical was created — no merge, no clobber...
        assert returned.id != original.id
        # ...and it does not claim the contested ISRC (NULLs are distinct).
        assert returned.isrc is None

        row = (
            await db_session.execute(
                select(DBTrack.title, DBTrack.album, DBTrack.duration_ms).where(
                    DBTrack.id == original.id
                )
            )
        ).one()
        assert row.title == "Gold Rush"
        assert row.album == "Debut"
        assert row.duration_ms == 200_000

    async def test_non_suspect_isrc_collision_reuses_the_owner(
        self, db_session: AsyncSession
    ):
        """Same-duration ISRC collision: the owner is reused, and — unlike the
        old upsert — the metadata it already holds is left as it was (only a
        blank column may take the payload's value)."""
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()

        original = await track_repo.save_track(
            Track(
                id=None,
                title="Gold Rush",
                artists=[ArtistCredit(credited_name="Neon Priest")],
                album="Debut",
                duration_ms=200_000,
                isrc="USNP12400001",
                user_id=TEST_USER_ID,
            )
        )
        (returned,) = await TrackResolutionService().ingest(
            "spotify",
            [
                ConnectorTrack(
                    connector_name="spotify",
                    connector_track_identifier="sp_gold_rush_deluxe",
                    title="Gold Rush",
                    artists=[ConnectorArtistCredit(credited_name="Neon Priest")],
                    album="Debut (Deluxe)",
                    duration_ms=200_500,  # within tolerance
                    isrc="USNP12400001",
                    album_identifier=None,
                )
            ],
            uow,
            user_id=TEST_USER_ID,
        )

        assert returned.id == original.id
        owner_album = (
            await db_session.execute(
                select(DBTrack.album).where(DBTrack.id == original.id)
            )
        ).scalar_one()
        assert owner_album == "Debut"
        method = (
            await db_session.execute(
                select(DBTrackMapping.match_method).where(
                    DBTrackMapping.track_id == original.id
                )
            )
        ).scalar_one()
        assert method == "isrc_match"


class TestEnrichmentResaveCreatesSingleCanonical:
    """FLIPPED characterization (FM3b-adjacent, fixed by reuse-before-create):
    the original pin recorded the Last.fm enrichment re-save INSERTing a
    duplicate canonical (the enriched copy) and orphaning the skeletal row.
    The reorder now builds the canonical ONCE, fully enriched, before any
    save — so a resolution produces exactly one canonical row, and it is the
    resolver's result carrying the enrichment and the Last.fm mappings.
    """

    async def test_enrichment_produces_single_enriched_canonical(
        self, db_session: AsyncSession
    ):
        uow = get_unit_of_work(db_session)

        info = MagicMock()
        info.lastfm_url = "https://www.last.fm/music/Neon+Priest/_/Orphaned"
        info.lastfm_album_name = "Debut"
        info.lastfm_duration = 100_000
        info.lastfm_mbid = None
        info.lastfm_artist_name = "Neon Priest"
        info.lastfm_title = "Orphaned"
        lastfm_client = AsyncMock()
        lastfm_client.get_track_info_comprehensive.return_value = info

        resolver = LastfmInwardResolver(lastfm_client=lastfm_client)
        result, _ = await resolver.resolve_to_canonical_tracks(
            ["neon priest::orphaned"], uow, user_id=TEST_USER_ID
        )
        resolved = result["neon priest::orphaned"]

        rows = (
            await db_session.execute(
                select(DBTrack.id, DBTrack.title, DBTrack.duration_ms).where(
                    func.lower(DBTrack.title) == "orphaned"
                )
            )
        ).all()
        # One resolution produces exactly ONE canonical row...
        assert len(rows) == 1
        (row,) = rows
        # ...it IS the resolver's result, carrying the enrichment (no orphan)...
        assert row.id == resolved.id
        assert row.duration_ms == 100_000
        # ...minted with the CORRECTED display casing, not the lowercased
        # identifier parts (v0.10.0 casing fix, convergence findings §5b).
        assert row.title == "Orphaned"
        # ...and it holds the Last.fm mappings (nothing dangling).
        mappings = (
            await db_session.execute(
                select(DBTrackMapping.id).where(DBTrackMapping.track_id == resolved.id)
            )
        ).all()
        assert mappings != []


class TestCrossDiscoveryReusesIsrcOwner:
    """FLIPPED characterization (FM3b, fixed by reuse-before-create): the
    original pin recorded the Last.fm inward flow creating a skeletal canonical
    BEFORE cross-discovery ran, so the ISRC-collision path split the recording
    (lastfm mappings on the skeletal side, spotify mapping on the ISRC owner,
    with a dangling skeletal row). Discovery now runs on an unsaved probe and
    returns a reuse decision, so — for a non-suspect (same-duration) collision —
    ONE canonical (the ISRC owner) ends up holding BOTH connectors' mappings,
    keeps its ISRC, and no dangling canonical is created.
    """

    async def test_isrc_collision_reuses_owner_no_dangling_canonical(
        self, db_session: AsyncSession
    ):
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()

        # Canonical A owns the ISRC. The "- Live" suffix keeps the resolver's
        # canonical-reuse lookup (which only strips parentheticals) from
        # matching it, so cross-discovery — not canonical reuse — runs.
        track_a = await track_repo.save_track(
            Track(
                id=None,
                title="Creep - Live",
                artists=[ArtistCredit(credited_name="Radiohead")],
                isrc="GBAYE9300106",
                duration_ms=238_000,
                user_id=TEST_USER_ID,
            )
        )

        # Last.fm getInfo enrichment payload (no MBID).
        info = MagicMock()
        info.lastfm_url = "https://www.last.fm/music/Radiohead/_/Creep"
        info.lastfm_album_name = "Pablo Honey"
        info.lastfm_duration = 238_000
        info.lastfm_mbid = None
        info.lastfm_artist_name = "Radiohead"
        info.lastfm_title = "Creep"
        lastfm_client = AsyncMock()
        lastfm_client.get_track_info_comprehensive.return_value = info

        # Spotify search returns a match carrying A's ISRC, same duration
        # (non-suspect collision).
        artist_mock = MagicMock()
        artist_mock.name = "Radiohead"
        # A string id, as Spotify sends: it rides on the mapping's credits,
        # which the artist minter reads.
        artist_mock.id = "sp_radiohead"
        spotify_match = MagicMock()
        spotify_match.id = "sp_creep_b"
        spotify_match.name = "Creep"
        spotify_match.artists = [artist_mock]
        spotify_match.duration_ms = 238_000
        spotify_match.album = MagicMock()
        spotify_match.album.name = "Pablo Honey"
        # Real values, as Spotify sends: the mapping write stores all three.
        spotify_match.album.id = "sp_pablo_honey"
        spotify_match.disc_number = 1
        spotify_match.track_number = 2
        spotify_match.external_ids = MagicMock(isrc="GBAYE9300106")
        spotify_match.model_dump.return_value = {"id": "sp_creep_b"}
        spotify_connector = AsyncMock()
        spotify_connector.connector_name = "spotify"
        spotify_connector.search_track.return_value = [spotify_match]

        resolver = LastfmInwardResolver(
            lastfm_client=lastfm_client,
            cross_discovery=SpotifyCrossDiscoveryProvider(
                spotify_connector=spotify_connector
            ),
        )
        result, _metrics = await resolver.resolve_to_canonical_tracks(
            ["radiohead::creep"], uow, user_id=TEST_USER_ID
        )

        resolved = result["radiohead::creep"]
        # ONE canonical holds everything: the resolver reused the ISRC owner.
        assert resolved.id == track_a.id

        # No dangling canonical — exactly one Track row exists for this recording.
        all_track_ids = set((await db_session.execute(select(DBTrack.id))).scalars())
        assert all_track_ids == {track_a.id}

        # Both connectors' mappings live on canonical A (the ISRC owner).
        lastfm_track_ids = set(
            (
                await db_session.execute(
                    select(DBTrackMapping.track_id).where(
                        DBTrackMapping.connector_name == "lastfm"
                    )
                )
            ).scalars()
        )
        assert lastfm_track_ids == {track_a.id}

        spotify_mapping_track_id = (
            await db_session.execute(
                select(DBTrackMapping.track_id)
                .join(
                    DBConnectorTrack,
                    DBConnectorTrack.id == DBTrackMapping.connector_track_id,
                )
                .where(DBConnectorTrack.connector_track_identifier == "sp_creep_b")
            )
        ).scalar_one()
        assert spotify_mapping_track_id == track_a.id

        # The ISRC owner keeps its ISRC (non-suspect merge, nothing stripped).
        resolved_isrc = (
            await db_session.execute(
                select(DBTrack.isrc).where(DBTrack.id == resolved.id)
            )
        ).scalar_one()
        assert resolved_isrc == "GBAYE9300106"
