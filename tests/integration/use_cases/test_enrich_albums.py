"""Album enrichment against the real album tables.

What a unit test cannot show: that an album an import minted, or an older
library's album with no cover and no positions, is identified and filled by
one batch, and is then no longer due.
"""

from collections.abc import Sequence
from uuid import UUID, uuid7

from attrs import evolve
import pytest
from sqlalchemy import select, text

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases.enrich_albums import (
    EnrichAlbumsCommand,
    EnrichAlbumsResult,
    EnrichAlbumsUseCase,
)
from src.application.use_cases.get_album_detail import (
    GetAlbumDetailCommand,
    GetAlbumDetailUseCase,
)
from src.domain.entities import ConnectorArtistCredit
from src.domain.entities.album import ConnectorAlbum
from src.domain.matching.album_enrichment import (
    AlbumPayload,
    AlbumQuery,
    ReleaseGroup,
    TrackPosition,
)
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumMapping,
    DBConnectorAlbum,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID, make_connector_track, put_in_library

BARCODE = "880319463921"


class FakeMusicBrainz:
    """One release group, and a record of what was asked.

    ``others`` are more groups that a search finds. The barcode leads to the
    group when ``knows_barcode``.
    """

    def __init__(self, group: ReleaseGroup) -> None:
        self.group = group
        self.others: list[ReleaseGroup] = []
        self.knows_barcode = False
        self.searched: list[AlbumQuery] = []

    async def find_by_barcode(
        self, barcodes: Sequence[str]
    ) -> BatchAnswers[str, list[ReleaseGroup]]:
        known = self.knows_barcode and BARCODE in barcodes
        return BatchAnswers({BARCODE: [self.group]} if known else {})

    async def get_release_groups(
        self, mbids: Sequence[str]
    ) -> BatchAnswers[str, ReleaseGroup]:
        return BatchAnswers(dict.fromkeys(mbids, self.group))

    async def search_release_groups(
        self, queries: Sequence[AlbumQuery]
    ) -> BatchAnswers[AlbumQuery, list[ReleaseGroup]]:
        self.searched += queries
        return BatchAnswers({query: [self.group, *self.others] for query in queries})


class FakeSpotify:
    """Full album objects, by id."""

    def __init__(self, *payloads: AlbumPayload) -> None:
        self.payloads = {p.record.connector_album_identifier: p for p in payloads}

    async def get_album_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, AlbumPayload]:
        return BatchAnswers({
            i: self.payloads[i] for i in identifiers if i in self.payloads
        })


class Shelf:
    """One user, one Spotify album with one track, and the services around it."""

    def __init__(self, session) -> None:
        self.session = session
        self.user_id = TEST_USER_ID
        self.group = ReleaseGroup(
            mbid=str(uuid7()),
            title="Swim",
            primary_credit="Caribou",
            album_type="album",
            secondary_types=frozenset(),
            first_release_date=None,
        )
        self.musicbrainz = FakeMusicBrainz(self.group)

    async def imports(
        self, title: str, album_id: str | None, album: str, **fields
    ) -> str:
        """Import one library track that states no cover and no position."""
        payload = make_connector_track(
            f"trk-{uuid7()}",
            **{
                "title": title,
                "artist": "Caribou",
                "connector_artist_identifier": f"ar-{self.user_id}",
                "album": album,
                "album_identifier": album_id,
            }
            | fields,
        )
        connector = fields.pop("connector_name", "spotify")
        uow = get_unit_of_work(self.session)
        _ = await TrackResolutionService().ingest(
            connector, [payload], uow, user_id=self.user_id
        )
        track_ids = await uow.get_connector_repository().find_tracks_by_connectors(
            [(connector, payload.connector_track_identifier)], user_id=self.user_id
        )
        await put_in_library(uow, *(track.id for track in track_ids.values()))
        await self.session.commit()
        return payload.connector_track_identifier

    def states(
        self,
        album_id: str,
        *tracks: str,
        credit: str = "Caribou",
        title: str = "Swim",
    ) -> FakeSpotify:
        return FakeSpotify(
            AlbumPayload(
                record=ConnectorAlbum(
                    "spotify",
                    album_id,
                    title,
                    artists=(ConnectorArtistCredit(credit),),
                    barcode=BARCODE,
                    raw_metadata={
                        "album_type": "album",
                        "images": [{"url": "https://img/1", "width": 640}],
                    },
                ),
                positions=tuple(
                    TrackPosition(track, 1, n) for n, track in enumerate(tracks, 1)
                ),
            )
        )

    async def due(self) -> list[UUID]:
        repo = get_unit_of_work(self.session).get_album_repository()
        return await repo.list_due_ids(user_id=self.user_id)

    async def enrich(self, spotify: FakeSpotify, monkeypatch) -> EnrichAlbumsResult:
        """Fill in every album that is due, as one batch."""
        uow = get_unit_of_work(self.session)
        monkeypatch.setattr(
            type(uow), "get_album_enrichment_provider", lambda _: self.musicbrainz
        )
        monkeypatch.setattr(
            "src.application.use_cases.enrich_albums.resolve_album_payload_connector",
            lambda _service, _uow: spotify,
        )
        result = await EnrichAlbumsUseCase().execute(
            EnrichAlbumsCommand(user_id=self.user_id, album_ids=await self.due()), uow
        )
        self.session.expire_all()
        return result

    async def albums(self) -> list[DBAlbum]:
        rows = await self.session.execute(
            select(DBAlbum).where(DBAlbum.user_id == self.user_id).order_by(DBAlbum.id)
        )
        return list(rows.scalars())


@pytest.fixture
def shelf(db_session) -> Shelf:
    return Shelf(db_session)


async def test_one_batch_identifies_and_completes_an_album(
    db_session, shelf, monkeypatch
):
    al = f"al-{uuid7()}"
    first = await shelf.imports("Sun", al, "Swim")
    second = await shelf.imports("Kaili", al, "Swim")
    shelf.musicbrainz.knows_barcode = True

    result = await shelf.enrich(shelf.states(al, second, first), monkeypatch)

    assert result.identified == 1
    assert shelf.musicbrainz.searched == []
    (album,) = await shelf.albums()
    assert album.release_group_mbid == shelf.group.mbid
    assert album.album_type == "album"
    repo = get_unit_of_work(db_session).get_album_repository()
    assert await repo.get_cover_urls([album.id], user_id=shelf.user_id) == {
        album.id: "https://img/1"
    }
    listed = await repo.get_album_tracks(album.id, user_id=shelf.user_id)
    assert [(t.track.title, t.track_number) for t in listed] == [
        ("Kaili", 1),
        ("Sun", 2),
    ]
    barcode = select(DBConnectorAlbum.barcode).where(
        DBConnectorAlbum.connector_album_identifier == al
    )
    assert await db_session.scalar(barcode) == BARCODE

    assert await shelf.due() == []


async def test_an_older_librarys_editions_become_the_oldest_album(
    db_session, shelf, monkeypatch
):
    """No format was stored, so only Spotify can tell that they are albums.

    MusicBrainz has the single of the title track too, under the same name.
    Spotify is asked first, so it is known which of the two groups is meant.
    """
    single = evolve(shelf.group, mbid=str(uuid7()), album_type="single")
    shelf.musicbrainz.others = [single]
    plain, deluxe, tidal = (f"al-{uuid7()}" for _ in range(3))
    first = await shelf.imports("Sun", plain, "Swim")
    second = await shelf.imports("Kaili", deluxe, "Swim (Deluxe Edition)")
    _ = await shelf.imports(
        "Bowls",
        tidal,
        "Swim",
        connector_name="tidal",
        album_metadata={"album_type": "album"},
    )
    kept, *gone = [album.id for album in await shelf.albums()]
    assert len(gone) == 2
    spotify = FakeSpotify(
        *shelf.states(plain, first).payloads.values(),
        *shelf.states(deluxe, second, title="Swim (Deluxe Edition)").payloads.values(),
    )

    result = await shelf.enrich(spotify, monkeypatch)

    assert (result.identified, result.unanswered) == (3, frozenset())
    assert [album.id for album in await shelf.albums()] == [kept]
    repo = get_unit_of_work(db_session).get_album_repository()
    listed = await repo.get_album_tracks(kept, user_id=shelf.user_id)
    assert {t.track.title for t in listed} == {"Sun", "Kaili", "Bowls"}
    mapped = await db_session.execute(
        select(DBConnectorAlbum.connector_album_identifier, DBAlbumMapping.is_primary)
        .join(DBAlbumMapping, DBAlbumMapping.connector_album_id == DBConnectorAlbum.id)
        .where(DBAlbumMapping.album_id == kept)
    )
    # One primary for each service, and the album keeps the one it had.
    assert {tuple(row) for row in mapped} == {
        (plain, True),
        (deluxe, False),
        (tidal, True),
        (shelf.group.mbid, True),
    }

    # The address of an album that is gone opens the one it is part of now.
    for album_id in gone:
        opened = await GetAlbumDetailUseCase().execute(
            GetAlbumDetailCommand(user_id=shelf.user_id, album_id=album_id),
            get_unit_of_work(db_session),
        )
        assert opened.album.id == kept
        assert len(opened.tracks) == 3
    # An import of the edition finds it too.
    _ = await shelf.imports("Hannibal", deluxe, "Swim (Deluxe Edition)")
    assert [album.id for album in await shelf.albums()] == [kept]


@pytest.mark.parametrize("has_single", [True, False])
async def test_a_single_keeps_its_page_and_its_own_group(
    db_session, shelf, monkeypatch, has_single
):
    for title, album_type in (("Sun", "album"), ("Kaili", "single")):
        _ = await shelf.imports(
            title, f"al-{uuid7()}", "Swim", album_metadata={"album_type": album_type}
        )
    single = evolve(shelf.group, mbid=str(uuid7()), album_type="single")
    shelf.musicbrainz.others = [single] if has_single else []

    _ = await shelf.enrich(FakeSpotify(), monkeypatch)

    assert [album.release_group_mbid for album in await shelf.albums()] == [
        shelf.group.mbid,
        single.mbid if has_single else None,
    ]


async def test_the_edition_states_who_a_compilation_is_by(
    db_session, shelf, monkeypatch
):
    al = f"al-{uuid7()}"
    track = await shelf.imports("Sun", al, "Now 45")
    (album_id,) = [album.id for album in await shelf.albums()]
    repo = get_unit_of_work(db_session).get_album_repository()
    before = await repo.get_album_by_id(album_id, user_id=shelf.user_id)
    assert (before.is_various, before.artists_display) == (False, "Caribou")
    spotify = shelf.states(al, track, credit="Various Artists")

    _ = await shelf.enrich(spotify, monkeypatch)

    after = await repo.get_album_by_id(album_id, user_id=shelf.user_id)
    assert (after.is_various, after.artists) == (True, ())
    assert shelf.musicbrainz.searched == []


async def test_the_edition_states_who_an_even_split_is_by(
    db_session, shelf, monkeypatch
):
    al = f"al-{uuid7()}"
    tracks = [
        await shelf.imports("Sun", al, "Swim"),
        await shelf.imports("Kaili", al, "Swim", artist="Koushik"),
    ]
    _ = await db_session.execute(
        text("UPDATE albums SET is_various = TRUE WHERE user_id = :user"),
        {"user": shelf.user_id},
    )
    _ = await db_session.execute(
        text("DELETE FROM album_artists WHERE user_id = :user"),
        {"user": shelf.user_id},
    )
    await db_session.commit()

    _ = await shelf.enrich(shelf.states(al, *tracks), monkeypatch)

    (album,) = await shelf.albums()
    assert shelf.musicbrainz.searched == [AlbumQuery("Swim", "Caribou")]
    assert album.release_group_mbid == shelf.group.mbid
    stored = (
        await get_unit_of_work(db_session)
        .get_album_repository()
        .get_album_by_id(album.id, user_id=shelf.user_id)
    )
    # Its artist is known, because one of its tracks is by the same one.
    assert [credit.credited_name for credit in stored.artists] == ["Caribou"]
    assert stored.artists[0].artist_id is not None


async def test_an_unidentified_album_is_filled_and_no_longer_due(
    db_session, shelf, monkeypatch
):
    al = f"al-{uuid7()}"
    track = await shelf.imports("Sun", al, "Swim")
    shelf.musicbrainz.group = evolve(shelf.group, primary_credit="Nobody")

    result = await shelf.enrich(shelf.states(al, track), monkeypatch)

    (album,) = await shelf.albums()
    assert (result.identified, album.release_group_mbid) == (0, None)
    repo = get_unit_of_work(db_session).get_album_repository()
    assert await repo.get_cover_urls([album.id], user_id=shelf.user_id) != {}
    assert await shelf.due() == []
