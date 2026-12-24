"""The artist lookup against the real artist tables.

What a unit test cannot show: that one MusicBrainz statement lands as an
identity on ``artists``, rows in ``artist_aliases``, a connector record, a
mapping and its resolution event, and that the artist is then no longer due.
"""

from collections.abc import Sequence
from uuid import UUID

import pytest
from sqlalchemy import select

from src.application.use_cases.enrich_artists import (
    EnrichArtistsCommand,
    EnrichArtistsResult,
    EnrichArtistsUseCase,
)
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.matching.artist_enrichment import ArtistAliasRecord, ArtistLookup
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistAlias,
    DBArtistMapping,
    DBConnectorArtist,
    DBResolutionEvent,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures.tenants import TEST_USER_ID

MBID = "d2f1f4f0-0000-4000-8000-00000000abcd"
TEED = ArtistLookup(
    mbid=MBID,
    name="Totally Enormous Extinct Dinosaurs",
    kind="person",
    disambiguation="Orlando Higginbottom",
    aliases=(ArtistAliasRecord(name="TEED", alias_type="Artist name", locale="en"),),
)


class FakeMusicBrainz:
    """Knows one artist, by the Spotify page ``sp-teed`` and by its names."""

    async def find_by_spotify_id(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, list[ArtistLookup]]:
        return BatchAnswers({i: [TEED] for i in identifiers if i == "sp-teed"})

    async def get_artists(
        self, mbids: Sequence[str]
    ) -> BatchAnswers[str, ArtistLookup]:
        return BatchAnswers(dict.fromkeys(mbids, TEED))

    async def search_artists(
        self, names: Sequence[str]
    ) -> BatchAnswers[str, list[ArtistLookup]]:
        return BatchAnswers({name: [TEED] for name in names})


class Shelf:
    """One user's favorited artists, and a MusicBrainz to ask."""

    def __init__(self, session, monkeypatch: pytest.MonkeyPatch) -> None:
        self.session = session
        self.uow = get_unit_of_work(session)
        monkeypatch.setattr(
            type(self.uow),
            "get_artist_enrichment_provider",
            lambda _: FakeMusicBrainz(),
        )

    async def artist(self, name: str, spotify_id: str | None = None) -> Artist:
        repo = self.uow.get_artist_repository()
        (saved,) = await repo.save_artists([Artist(name=name, user_id=TEST_USER_ID)])
        await repo.favorites.favorite(saved.id, user_id=TEST_USER_ID)
        if spotify_id:
            connectors = self.uow.get_artist_connector_repository()
            stored = await connectors.upsert_records(
                "spotify", [ConnectorArtist("spotify", spotify_id, name)]
            )
            await connectors.claim_mappings([
                {
                    "user_id": TEST_USER_ID,
                    "artist_id": saved.id,
                    "connector_artist_id": stored[spotify_id].id,
                    "connector_name": "spotify",
                    "match_method": "direct",
                    "confidence": 100,
                }
            ])
        return saved

    async def due(self) -> list[UUID]:
        repo = self.uow.get_artist_repository()
        return await repo.list_due_ids(user_id=TEST_USER_ID)

    async def enrich(self) -> EnrichArtistsResult:
        """Look up every artist that is due, as one batch."""
        result = await EnrichArtistsUseCase().execute(
            EnrichArtistsCommand(user_id=TEST_USER_ID, artist_ids=await self.due()),
            self.uow,
        )
        self.session.expire_all()
        return result

    async def musicbrainz_owners(self) -> list[UUID]:
        rows = await self.session.scalars(
            select(DBArtistMapping.artist_id).where(
                DBArtistMapping.connector_name == "musicbrainz"
            )
        )
        return list(rows)


@pytest.fixture
def shelf(db_session, monkeypatch) -> Shelf:
    return Shelf(db_session, monkeypatch)


async def test_one_batch_stores_all_that_musicbrainz_knows(db_session, shelf):
    # Another spelling, which only the Spotify page can place.
    artist = await shelf.artist("T.E.E.D. (official)", "sp-teed")

    result = await shelf.enrich()

    assert (result.identified, result.unanswered) == (1, frozenset())
    stored = await db_session.get(DBArtist, artist.id)
    assert (stored.mbid, stored.kind) == (MBID, "person")
    aliases = await db_session.execute(
        select(DBArtistAlias.name, DBArtistAlias.is_primary)
        .join(DBConnectorArtist)
        .where(DBConnectorArtist.connector_artist_identifier == MBID)
    )
    assert {tuple(row) for row in aliases} == {
        ("Totally Enormous Extinct Dinosaurs", True),
        ("TEED", False),
    }
    assert await shelf.musicbrainz_owners() == [artist.id]
    events = await db_session.scalars(
        select(DBResolutionEvent.entity_kind).where(
            DBResolutionEvent.connector_name == "musicbrainz"
        )
    )
    assert list(events) == ["artist"]
    assert await shelf.due() == []


async def test_two_artists_on_one_id_keep_it_and_the_first_maps_it(db_session, shelf):
    """The same act imported from two services, and never merged by name."""
    first = await shelf.artist("TEED", "sp-teed")
    second = await shelf.artist("Totally Enormous Extinct Dinosaurs")

    result = await shelf.enrich()

    assert result.identified == 2
    for artist in (first, second):
        assert (await db_session.get(DBArtist, artist.id)).mbid == MBID
    assert await shelf.musicbrainz_owners() == [first.id]


async def test_an_artist_that_nobody_knows_is_no_longer_due(db_session, shelf):
    artist = await shelf.artist("Halden Fjord")

    result = await shelf.enrich()

    assert result.identified == 0
    stored = await db_session.get(DBArtist, artist.id)
    assert (stored.mbid, stored.enriched_at is None) == (None, False)
    assert await shelf.due() == []
