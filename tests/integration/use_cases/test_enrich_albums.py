"""Album enrichment against the real album tables.

What a unit test cannot show: that an album an import minted, or an older
library's album with no cover and no positions, is identified and filled by
one batch, and is then no longer due.
"""

from collections.abc import Sequence
import json
from uuid import UUID, uuid7

from attrs import evolve
import pytest
from sqlalchemy import select, text

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared import due_batches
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
from src.domain.entities.album import ConnectorAlbum, ConnectorAlbumPlacement
from src.domain.entities.album_facts import AlbumCover, AlbumFacts
from src.domain.matching.album_enrichment import (
    AlbumPayload,
    AlbumQuery,
    ReleaseGroup,
    TrackPosition,
)
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.repositories.connector import ConnectorMappingSpec
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumMapping,
    DBConnectorAlbum,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID, make_connector_track, put_in_library
from tests.fixtures.mocks import WatchedService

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


class FakeService:
    """The full albums of one service, by id."""

    def __init__(self, *payloads: AlbumPayload) -> None:
        self.payloads = {p.record.connector_album_identifier: p for p in payloads}

    async def get_album_payloads(
        self, identifiers: Sequence[str]
    ) -> BatchAnswers[str, AlbumPayload]:
        return BatchAnswers({
            i: self.payloads[i] for i in identifiers if i in self.payloads
        })


class SignedOut:
    """A service that the user is not signed in to."""

    async def get_album_payloads(self, identifiers: Sequence[str]) -> None:
        raise RuntimeError("signed out")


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
        service: str = "spotify",
        format: str = "album",
        barcode: str = BARCODE,
    ) -> FakeService:
        return FakeService(
            AlbumPayload(
                record=ConnectorAlbum(
                    service,
                    album_id,
                    title,
                    artists=(ConnectorArtistCredit(credit),),
                    barcode=barcode,
                    format=format,
                    covers=(AlbumCover("https://img/1", 640),),
                ),
                positions=tuple(
                    TrackPosition(track, 1, n) for n, track in enumerate(tracks, 1)
                ),
            )
        )

    async def due(self) -> list[UUID]:
        repo = get_unit_of_work(self.session).get_album_repository()
        return await repo.list_due_ids(user_id=self.user_id)

    async def enrich(
        self,
        spotify: FakeService,
        monkeypatch,
        *,
        apple: FakeService | SignedOut | None = None,
        only: Sequence[UUID] | None = None,
    ) -> EnrichAlbumsResult:
        """Fill in every album that is due, or ``only`` these, as one batch."""
        services = {"spotify": spotify, "apple": apple or FakeService()}
        uow = get_unit_of_work(self.session)
        monkeypatch.setattr(
            type(uow), "get_album_enrichment_provider", lambda _: self.musicbrainz
        )
        monkeypatch.setattr(
            "src.application.use_cases.enrich_albums.resolve_album_payload_connector",
            lambda service, _uow: services[service],
        )
        result = await EnrichAlbumsUseCase().execute(
            EnrichAlbumsCommand(
                user_id=self.user_id,
                album_ids=await self.due() if only is None else only,
            ),
            uow,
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
        album_facts=AlbumFacts(format="album"),
    )
    kept, *gone = [album.id for album in await shelf.albums()]
    assert len(gone) == 2
    spotify = FakeService(
        *shelf.states(plain, first).payloads.values(),
        # Another product, so only the release group joins the two.
        *shelf.states(
            deluxe, second, title="Swim (Deluxe Edition)", barcode="880319463938"
        ).payloads.values(),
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
            title, f"al-{uuid7()}", "Swim", album_facts=AlbumFacts(format=album_type)
        )
    single = evolve(shelf.group, mbid=str(uuid7()), album_type="single")
    shelf.musicbrainz.others = [single] if has_single else []

    _ = await shelf.enrich(FakeService(), monkeypatch)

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


class TestAnAlbumThatAnotherReleaseLookedUp:
    """It is marked, and its edition is read, but the album's columns are empty.

    The release before 078 leaves this, and so does a downgrade.
    """

    async def _stored(
        self, shelf: Shelf, service: str, payload: dict[str, object]
    ) -> tuple[str, FakeService]:
        """The edition, and the service that knows it."""
        identifier = f"al-{uuid7()}"
        song = await shelf.imports(
            "Sun", identifier, "Swim", connector_name=service, album_facts=AlbumFacts()
        )
        _ = await shelf.session.execute(
            text(
                "UPDATE connector_albums SET barcode = :barcode,"
                " raw_metadata = CAST(:payload AS jsonb)"
                " WHERE connector_album_identifier = :identifier"
            ),
            {
                "barcode": BARCODE,
                "payload": json.dumps(payload),
                "identifier": identifier,
            },
        )
        _ = await shelf.session.execute(
            text(
                "UPDATE albums SET enriched_at = now(), release_group_mbid = :mbid"
                " WHERE user_id = :user"
            ),
            {"mbid": shelf.group.mbid, "user": shelf.user_id},
        )
        await shelf.session.commit()
        return identifier, shelf.states(identifier, song, service=service)

    async def _facts(self, shelf: Shelf, identifier: str) -> tuple[object, ...]:
        rows = await shelf.session.execute(
            text(
                "SELECT format, release_date, covers->0->>'url' FROM connector_albums"
                " WHERE connector_album_identifier = :identifier"
            ),
            {"identifier": identifier},
        )
        return tuple(rows.one())

    async def test_spotifys_payload_is_enough(self, db_session, shelf, monkeypatch):
        identifier, _ = await self._stored(
            shelf,
            "spotify",
            {
                "album_type": "album",
                "release_date": "2010-04-20",
                "images": [{"url": "https://img/stored", "width": 640}],
            },
        )
        (album,) = await shelf.albums()
        repo = get_unit_of_work(db_session).get_album_repository()
        # The page and the lists ask this, and the CLI asks ``due``.
        shown = await repo.get_album_by_id(album.id, user_id=shelf.user_id)
        assert shown.enriched_at is None
        assert await shelf.due() == [album.id]
        spotify = WatchedService(FakeService(), db_session)

        _ = await shelf.enrich(spotify, monkeypatch)

        assert await self._facts(shelf, identifier) == (
            "album",
            "2010-04-20",
            "https://img/stored",
        )
        assert spotify.asked == []
        assert await shelf.due() == []

    async def test_apple_is_asked_again(self, shelf, monkeypatch):
        identifier, apple = await self._stored(
            shelf, "apple", {"upc": BARCODE, "release_date": "2010-04-20"}
        )

        _ = await shelf.enrich(FakeService(), monkeypatch, apple=apple)

        assert await self._facts(shelf, identifier) == (
            "album",
            "2010-04-20",
            "https://img/1",
        )
        assert await shelf.due() == []


async def test_a_service_that_is_signed_out_costs_the_others_nothing(
    shelf, monkeypatch
):
    """The first batches hold only albums that it alone could read."""
    shelf.musicbrainz.group = evolve(shelf.group, primary_credit="Nobody")
    for n in range(4):
        _ = await shelf.imports(
            f"Song {n}", f"ap-{uuid7()}", f"On Apple {n}", connector_name="apple"
        )
    al = f"al-{uuid7()}"
    spotify = shelf.states(al, await shelf.imports("Sun", al, "Swim"))
    monkeypatch.setattr(due_batches, "_BATCH_SIZE", 2)

    result = await due_batches.enrich_in_batches(
        "album",
        await shelf.due(),
        lambda batch: shelf.enrich(
            spotify, monkeypatch, apple=SignedOut(), only=list(batch)
        ),
    )

    assert result.summary_metrics.get("unanswered") == 4
    albums = {album.title: album.enriched_at for album in await shelf.albums()}
    assert albums.pop("Swim") is not None
    assert set(albums.values()) == {None}


@pytest.mark.parametrize("knows_barcode", [True, False])
async def test_no_connection_is_held_while_a_service_is_asked(
    db_session, shelf, monkeypatch, knows_barcode
):
    """The album has a barcode, and there is nothing to join or to map by it."""
    al = f"al-{uuid7()}"
    track = await shelf.imports("Sun", al, "Swim")
    shelf.musicbrainz.knows_barcode = knows_barcode
    spotify = WatchedService(shelf.states(al, track), db_session)
    shelf.musicbrainz = WatchedService(shelf.musicbrainz, db_session)

    _ = await shelf.enrich(spotify, monkeypatch)

    then = "get_release_groups" if knows_barcode else "search_release_groups"
    assert spotify.asked == [("get_album_payloads", False)]
    assert shelf.musicbrainz.asked == [("find_by_barcode", False), (then, False)]


class TestOneBarcode:
    """An album that Spotify has and one that Apple has, and MusicBrainz has neither."""

    async def _two(
        self, shelf: Shelf, *, apple_title: str = "Swim (Deluxe Version)"
    ) -> tuple[list[UUID], FakeService, FakeService]:
        """The albums, oldest first, and what the services say of them."""
        shelf.musicbrainz.group = evolve(shelf.group, primary_credit="Nobody")
        on_spotify, on_apple = f"al-{uuid7()}", f"ap-{uuid7()}"
        first = await shelf.imports("Sun", on_spotify, "Swim")
        second = await shelf.imports(
            "Kaili",
            on_apple,
            apple_title,
            connector_name="apple",
            connector_artist_identifier=None,
        )
        return (
            [album.id for album in await shelf.albums()],
            shelf.states(on_spotify, first),
            shelf.states(
                on_apple, second, title=apple_title, service="apple", format="ep"
            )
            if apple_title.endswith("EP")
            else shelf.states(on_apple, second, title=apple_title, service="apple"),
        )

    @pytest.mark.parametrize("first_read", ["spotify", "apple", "together"])
    async def test_they_are_one_album_once_both_were_read(
        self, db_session, shelf, monkeypatch, first_read
    ):
        (older, newer), spotify, apple = await self._two(shelf)
        looks = {
            "spotify": [[older], [newer]],
            "apple": [[newer], [older]],
            "together": [[older, newer]],
        }[first_read]

        for only in looks:
            assert len(await shelf.albums()) == 2
            _ = await shelf.enrich(spotify, monkeypatch, apple=apple, only=only)

        assert [album.id for album in await shelf.albums()] == [older]
        opened = await GetAlbumDetailUseCase().execute(
            GetAlbumDetailCommand(user_id=shelf.user_id, album_id=newer),
            get_unit_of_work(db_session),
        )
        assert opened.album.id == older
        assert {t.track.title for t in opened.tracks} == {"Sun", "Kaili"}
        (credit,) = opened.album.artists
        assert credit.artist_id is not None
        # The next song of the Apple edition finds the album.
        (on_apple,) = apple.payloads
        _ = await shelf.imports("Bowls", on_apple, "Swim", connector_name="apple")
        assert [album.id for album in await shelf.albums()] == [older]

    async def test_the_older_one_is_linked_to_its_artist_outside_the_batch(
        self, db_session, shelf, monkeypatch
    ):
        """An older library's album has a credit that is only a name."""
        (older, newer), spotify, apple = await self._two(shelf)
        _ = await shelf.enrich(spotify, monkeypatch, only=[older])
        _ = await db_session.execute(
            text("UPDATE album_artists SET artist_id = NULL WHERE album_id = :id"),
            {"id": older},
        )
        await db_session.commit()

        _ = await shelf.enrich(spotify, monkeypatch, apple=apple, only=[newer])

        linked = await db_session.execute(
            text(
                "SELECT c.album_id, a.name FROM album_artists c"
                " LEFT JOIN artists a ON a.id = c.artist_id WHERE c.user_id = :user"
            ),
            {"user": shelf.user_id},
        )
        assert [tuple(row) for row in linked] == [(older, "Caribou")]

    async def test_the_older_one_takes_the_identity(
        self, db_session, shelf, monkeypatch
    ):
        (older, newer), spotify, apple = await self._two(shelf)
        _ = await db_session.execute(
            text(
                "UPDATE albums SET release_group_mbid = 'rg-1', album_type = 'album',"
                " release_date = '2010-04-20' WHERE id = :id"
            ),
            {"id": newer},
        )
        await db_session.commit()

        _ = await shelf.enrich(spotify, monkeypatch, apple=apple)

        (album,) = await shelf.albums()
        assert (album.id, album.release_group_mbid) == (older, "rg-1")
        assert (album.album_type, album.release_date.year) == ("album", 2010)

    @pytest.mark.parametrize("apple_title", ["Up in Flames", "Swim - EP"])
    async def test_another_title_or_format_stays_an_album_of_its_own(
        self, shelf, monkeypatch, apple_title
    ):
        albums, spotify, apple = await self._two(shelf, apple_title=apple_title)

        _ = await shelf.enrich(spotify, monkeypatch, apple=apple)

        assert [album.id for album in await shelf.albums()] == albums

    async def test_the_album_shows_the_service_that_only_a_song_is_on(
        self, db_session, shelf, monkeypatch
    ):
        """An export sent the song to Apple, which has it on the same product."""
        on_spotify, on_apple = f"al-{uuid7()}", f"ap-{uuid7()}"
        song = await shelf.imports("Sun", on_spotify, "Swim")
        (album_id,) = [album.id for album in await shelf.albums()]
        await self._also_on_apple(db_session, shelf, on_apple)

        _ = await shelf.enrich(
            shelf.states(on_spotify, song),
            monkeypatch,
            apple=shelf.states(on_apple, service="apple"),
        )

        mapped = await db_session.execute(
            select(DBAlbumMapping.connector_name, DBAlbumMapping.match_method).where(
                DBAlbumMapping.album_id == album_id,
                DBAlbumMapping.connector_name != "musicbrainz",
            )
        )
        assert {tuple(row) for row in mapped} == {
            ("spotify", "direct"),
            ("apple", "direct"),
        }

    @pytest.mark.parametrize("shared", ["barcode", "release group"])
    @pytest.mark.parametrize("on_it", ["the album", "only a song"])
    async def test_an_unread_edition_of_an_album_outside_the_batch_is_read_later(
        self, db_session, shelf, monkeypatch, shared, on_it
    ):
        """The user opens the older album, and the newer one becomes part of it."""
        first, second, on_apple = (f"x-{uuid7()}" for _ in range(3))
        song = await shelf.imports("Sun", first, "Swim")
        other = await shelf.imports("Kaili", second, "Swim")
        older, newer = [album.id for album in await shelf.albums()]
        unread = await shelf.imports(
            "Bowls", on_apple, "Swim", connector_name="apple", album_facts=AlbumFacts()
        )
        (alone,) = {album.id for album in await shelf.albums()} - {older, newer}
        # A join by name leaves an album on two services like this.
        moved = {"newer": newer, "alone": alone}
        for statement in (
            "UPDATE album_mappings SET album_id = :newer WHERE album_id = :alone"
            if on_it == "the album"
            else "DELETE FROM album_mappings WHERE album_id = :alone",
            "UPDATE tracks SET album_id = :newer WHERE album_id = :alone",
            "DELETE FROM album_artists WHERE album_id = :alone",
            "DELETE FROM albums WHERE id = :alone",
        ):
            _ = await db_session.execute(
                text(statement),
                {k: v for k, v in moved.items() if f":{k}" in statement},
            )
        await db_session.commit()
        # The newer one was looked up, but not at Apple.
        states = shelf.states(second, other).payloads
        if shared == "release group":
            states = {
                second: evolve(
                    states[second], record=evolve(states[second].record, barcode="2")
                )
            }
            _ = await db_session.execute(
                text("UPDATE albums SET release_group_mbid = :mbid WHERE id = :id"),
                {"mbid": shelf.group.mbid, "id": newer},
            )
        else:
            shelf.musicbrainz.group = evolve(shelf.group, primary_credit="Nobody")
        uow = get_unit_of_work(db_session)
        _ = await uow.get_connector_repository().store_album_payloads(
            "spotify", list(states.values())
        )
        await db_session.commit()
        apple = shelf.states(on_apple, unread, service="apple", barcode="3")

        _ = await shelf.enrich(
            shelf.states(first, song), monkeypatch, apple=apple, only=[older]
        )

        (album,) = await shelf.albums()
        assert (album.id, album.enriched_at, album.lookup_version) == (
            older,
            None,
            None,
        )
        assert await shelf.due() == [older]
        _ = await shelf.enrich(FakeService(), monkeypatch, apple=apple)
        barcode = select(DBConnectorAlbum.barcode).where(
            DBConnectorAlbum.connector_album_identifier == on_apple
        )
        assert await db_session.scalar(barcode) == "3"
        assert await shelf.due() == []

    async def _also_on_apple(self, session, shelf: Shelf, on_apple: str) -> None:
        uow = get_unit_of_work(session)
        (track,) = (
            await uow.get_track_repository().list_tracks(user_id=shelf.user_id)
        )["tracks"]
        _ = await uow.get_connector_repository().map_tracks_to_connectors([
            ConnectorMappingSpec(
                track=track,
                connector="apple",
                connector_id=f"trk-{uuid7()}",
                match_method="isrc",
                confidence=100,
                album=ConnectorAlbumPlacement(
                    album_identifier=on_apple,
                    title="Swim",
                    artists=(),
                    facts=AlbumFacts(),
                    disc_number=1,
                    track_number=1,
                ),
            )
        ])
        await session.commit()
