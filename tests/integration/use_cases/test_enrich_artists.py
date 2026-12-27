"""The artist lookup against the real artist tables.

What a unit test cannot show: that one MusicBrainz statement lands as an
identity on ``artists``, rows in ``artist_aliases``, a connector record, a
mapping and its resolution event, that the artist is then no longer due, and that
two artists whose pages lead to one are shown as one until that changes.
"""

from collections.abc import Sequence
from uuid import UUID

import pytest
from sqlalchemy import select

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases.answer_same_artist import (
    AnswerSameArtistCommand,
    AnswerSameArtistResult,
    AnswerSameArtistUseCase,
    UndoSameArtistAnswerCommand,
    UndoSameArtistAnswerUseCase,
)
from src.application.use_cases.enrich_artists import (
    EnrichArtistsCommand,
    EnrichArtistsResult,
    EnrichArtistsUseCase,
)
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.matching.artist_enrichment import (
    ArtistAliasRecord,
    ArtistLookup,
    ArtistPage,
)
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistAlias,
    DBArtistMapping,
    DBConnectorArtist,
    DBResolutionEvent,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_track
from tests.fixtures.mocks import WatchedService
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
    """Knows one artist by its names, and which artists each page is linked to.

    ``down`` are pages that it gives no answer for.
    """

    def __init__(self) -> None:
        self.links: dict[str, list[str]] = {"sp-teed": [MBID]}
        self.down: frozenset[str] = frozenset()

    async def find_by_page(
        self, pages: Sequence[ArtistPage]
    ) -> BatchAnswers[ArtistPage, list[str]]:
        return BatchAnswers(
            {
                page: self.links[page[1]]
                for page in pages
                if page[1] in self.links and page[1] not in self.down
            },
            frozenset(page for page in pages if page[1] in self.down),
        )

    async def get_artists(
        self, mbids: Sequence[str]
    ) -> BatchAnswers[str, ArtistLookup]:
        return BatchAnswers({
            mbid: TEED if mbid == MBID else ArtistLookup(mbid, f"Artist {mbid}")
            for mbid in mbids
        })

    async def search_artists(
        self, names: Sequence[str]
    ) -> BatchAnswers[str, list[ArtistLookup]]:
        return BatchAnswers({name: [TEED] for name in names})


class Shelf:
    """One user's favorited artists, and a MusicBrainz to ask."""

    def __init__(self, session, monkeypatch: pytest.MonkeyPatch) -> None:
        self.session = session
        self.uow = get_unit_of_work(session)
        self.musicbrainz = FakeMusicBrainz()
        monkeypatch.setattr(
            type(self.uow),
            "get_artist_enrichment_provider",
            lambda _: self.musicbrainz,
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

    async def enrich(self, *artists: Artist) -> EnrichArtistsResult:
        """Look up these artists as one batch, or every one that is due."""
        ids = [artist.id for artist in artists] or await self.due()
        result = await EnrichArtistsUseCase().execute(
            EnrichArtistsCommand(user_id=TEST_USER_ID, artist_ids=ids), self.uow
        )
        self.session.expire_all()
        return result

    async def say(
        self, one: Artist, other: Artist, same: bool
    ) -> AnswerSameArtistResult:
        result = await AnswerSameArtistUseCase().execute(
            AnswerSameArtistCommand(TEST_USER_ID, one.id, other.id, same), self.uow
        )
        self.session.expire_all()
        return result

    async def are_one(self, one: Artist, other: Artist) -> bool:
        groups = await self.uow.get_artist_group_repository().get_groups(
            [one.id, other.id], user_id=TEST_USER_ID
        )
        return groups[one.id].lead_id == groups[other.id].lead_id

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
    """One of them only by its name, which is no proof that they are one act."""
    first = await shelf.artist("TEED", "sp-teed")
    second = await shelf.artist("Totally Enormous Extinct Dinosaurs")

    result = await shelf.enrich()

    assert result.identified == 2
    for artist in (first, second):
        assert (await db_session.get(DBArtist, artist.id)).mbid == MBID
    assert await shelf.musicbrainz_owners() == [first.id]
    assert not await shelf.are_one(first, second)


async def test_an_artist_that_nobody_knows_is_no_longer_due(db_session, shelf):
    artist = await shelf.artist("Halden Fjord")

    result = await shelf.enrich()

    assert result.identified == 0
    stored = await db_session.get(DBArtist, artist.id)
    assert (stored.mbid, stored.enriched_at is None) == (None, False)
    assert await shelf.due() == []


async def test_no_connection_is_held_while_musicbrainz_is_asked(db_session, shelf):
    _ = await shelf.artist("T.E.E.D. (official)", "sp-teed")
    _ = await shelf.artist("Halden Fjord")
    shelf.musicbrainz = WatchedService(shelf.musicbrainz, db_session)

    _ = await shelf.enrich()

    assert shelf.musicbrainz.asked == [
        ("find_by_page", False),
        ("get_artists", False),
        ("search_artists", False),
    ]


class TestTwoPagesOfOneAct:
    """``shelf.musicbrainz.links`` says which artists each page is linked to."""

    @pytest.fixture
    async def twins(self, shelf: Shelf) -> tuple[Artist, Artist]:
        return await shelf.artist("TEED", "sp-1"), await shelf.artist(
            "T.E.E.D.", "sp-2"
        )

    @pytest.mark.parametrize(
        ("links", "are_one"),
        [
            ({"sp-1": ["mb-1"], "sp-2": ["mb-1"]}, True),
            ({"sp-1": ["mb-1"], "sp-2": ["mb-1", "mb-2"]}, False),
            ({"sp-1": ["mb-1"], "sp-2": ["mb-2"]}, False),
            ({"sp-1": ["mb-1"]}, False),
        ],
        ids=["one-act", "a-page-of-two-acts", "two-acts", "one-page-unknown"],
    )
    async def test_only_pages_that_each_lead_to_the_same_one_join(
        self, shelf: Shelf, twins, links, are_one
    ):
        shelf.musicbrainz.links = links

        _ = await shelf.enrich()

        assert await shelf.are_one(*twins) is are_one

    async def test_two_lookups_that_each_find_a_half_join(self, shelf: Shelf, twins):
        """The page of an artist can be open long before the other one is seen."""
        shelf.musicbrainz.links = {"sp-1": ["mb-1"], "sp-2": ["mb-1"]}

        for twin in twins:
            _ = await shelf.enrich(twin)

        assert await shelf.are_one(*twins)

    async def test_a_link_that_moves_ends_the_join_and_no_answer_does_not(
        self, shelf: Shelf, twins
    ):
        one, _ = twins
        shelf.musicbrainz.links = {"sp-1": ["mb-1"], "sp-2": ["mb-1"]}
        _ = await shelf.enrich()

        shelf.musicbrainz.links = {"sp-1": ["mb-1"], "sp-2": ["mb-2"]}
        shelf.musicbrainz.down = frozenset({"sp-1"})
        _ = await shelf.enrich(one)
        assert await shelf.are_one(*twins)

        shelf.musicbrainz.down = frozenset()
        _ = await shelf.enrich(one)
        assert not await shelf.are_one(*twins)

    async def test_the_users_join_outlives_the_proof(self, shelf: Shelf, twins):
        shelf.musicbrainz.links = {"sp-1": ["mb-1"], "sp-2": ["mb-1"]}
        _ = await shelf.enrich()
        _ = await shelf.say(*twins, same=True)

        shelf.musicbrainz.links = {"sp-1": ["mb-1"], "sp-2": ["mb-2"]}
        _ = await shelf.enrich(*twins)

        assert await shelf.are_one(*twins)

    async def test_what_the_user_parted_stays_parted_until_it_is_undone(
        self, shelf: Shelf, twins
    ):
        shelf.musicbrainz.links = {"sp-1": ["mb-1"], "sp-2": ["mb-1"]}
        _ = await shelf.enrich()

        answer = await shelf.say(*twins, same=False)
        _ = await shelf.enrich(*twins)
        assert not await shelf.are_one(*twins)

        _ = await UndoSameArtistAnswerUseCase().execute(
            UndoSameArtistAnswerCommand(TEST_USER_ID, answer.replaced), shelf.uow
        )
        assert await shelf.are_one(*twins)


async def test_a_song_on_each_of_two_services_leads_to_one_artist(shelf: Shelf):
    """Each service's id makes an artist of its own, and a shared name joins nobody."""
    for service, song in (("spotify", "Airbag"), ("apple", "Lucky")):
        payload = make_connector_track(
            f"trk-{song}",
            service,
            title=song,
            artist="Radiohead",
            connector_artist_identifier=f"radiohead on {service}",
        )
        _ = await TrackResolutionService().ingest(
            service, [payload], shelf.uow, user_id=TEST_USER_ID
        )
    on_spotify, on_apple = await shelf.session.scalars(
        select(DBArtist).order_by(DBArtist.created_at, DBArtist.id)
    )
    twins = (
        Artist(name="Radiohead", user_id=TEST_USER_ID, id=on_spotify.id),
        Artist(name="Radiohead", user_id=TEST_USER_ID, id=on_apple.id),
    )
    assert not await shelf.are_one(*twins)
    shelf.musicbrainz.links = {
        "radiohead on spotify": ["mb-radiohead"],
        "radiohead on apple": ["mb-radiohead"],
    }

    _ = await shelf.enrich(*twins)
    assert await shelf.are_one(*twins)

    _ = await shelf.say(*twins, same=False)
    _ = await shelf.enrich(*twins)
    assert not await shelf.are_one(*twins)
