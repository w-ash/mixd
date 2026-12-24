"""Album enrichment against the real album tables.

What a unit test cannot show: that an album an import minted, or an older
library's album with no cover and no positions, is identified and filled by
one run, and that the next run has nothing left to do for it.
"""

from collections.abc import Sequence
from uuid import uuid7

from attrs import evolve
import pytest
from sqlalchemy import select, text

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases.enrich_albums import (
    EnrichAlbumsCommand,
    EnrichAlbumsUseCase,
)
from src.application.use_cases.get_album_detail import (
    GetAlbumDetailCommand,
    GetAlbumDetailUseCase,
)
from src.domain.entities import ConnectorArtistCredit
from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.operations import OperationResult
from src.domain.matching.album_enrichment import (
    AlbumPayload,
    AlbumPayloads,
    Release,
    ReleaseGroup,
    TrackPosition,
)
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumMapping,
    DBConnectorAlbum,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID, make_connector_track, put_in_library


class FakeMusicBrainz:
    """One release group, and a record of what was asked.

    ``others`` are more groups that a search finds.
    """

    def __init__(self, group: ReleaseGroup) -> None:
        self.group = group
        self.others: list[ReleaseGroup] = []
        self.asked: list[str] = []

    async def search_release_groups(
        self, title: str, artist: str
    ) -> list[ReleaseGroup]:
        self.asked.append(f"search {title} by {artist}")
        return [self.group, *self.others]

    async def lookup_release_group(self, mbid: str) -> ReleaseGroup:
        self.asked.append(f"group {mbid}")
        return next(g for g in (self.group, *self.others) if g.mbid == mbid)

    async def lookup_release(self, mbid: str) -> Release:
        self.asked.append(f"release {mbid}")
        return Release(mbid, "Swim", "720642442524", self.group)


class FakeSpotify:
    """Full album objects, by id."""

    def __init__(self, *payloads: AlbumPayload) -> None:
        self.payloads = {p.record.connector_album_identifier: p for p in payloads}

    async def get_album_payloads(self, identifiers: Sequence[str]) -> AlbumPayloads:
        return AlbumPayloads(
            found={i: self.payloads[i] for i in identifiers if i in self.payloads}
        )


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
                    barcode="880319463921",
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

    async def enrich(self, spotify: FakeSpotify, monkeypatch) -> OperationResult:
        uow = get_unit_of_work(self.session)
        monkeypatch.setattr(
            type(uow), "get_album_enrichment_provider", lambda _: self.musicbrainz
        )
        monkeypatch.setattr(
            "src.application.use_cases.enrich_albums.resolve_album_payload_connector",
            lambda _service, _uow: spotify,
        )
        result = await EnrichAlbumsUseCase().execute(
            EnrichAlbumsCommand(user_id=self.user_id), uow
        )
        self.session.expire_all()
        return result.result

    async def albums(self) -> list[DBAlbum]:
        rows = await self.session.execute(
            select(DBAlbum).where(DBAlbum.user_id == self.user_id).order_by(DBAlbum.id)
        )
        return list(rows.scalars())


@pytest.fixture
def shelf(db_session) -> Shelf:
    return Shelf(db_session)


async def test_one_run_identifies_and_completes_an_album(
    db_session, shelf, monkeypatch
):
    al = f"al-{uuid7()}"
    first = await shelf.imports("Sun", al, "Swim")
    second = await shelf.imports("Kaili", al, "Swim")
    spotify = shelf.states(al, second, first)

    result = await shelf.enrich(spotify, monkeypatch)

    assert result.summary_metrics.get("resolved") == 1
    assert result.summary_metrics.get("tracks_placed") == 2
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
    assert await db_session.scalar(barcode) == "880319463921"

    # Nothing is due: identified, covered, placed, and its credit linked.
    shelf.musicbrainz.asked.clear()
    again = await shelf.enrich(spotify, monkeypatch)

    assert again.summary_metrics.get("albums_processed") == 0
    assert shelf.musicbrainz.asked == []


async def test_a_stored_release_identifies_without_a_search(
    db_session, shelf, monkeypatch
):
    al, release = f"al-{uuid7()}", str(uuid7())
    for title in ("Sun", "Kaili"):
        isrc = f"USTST{uuid7().int % 10**7:07d}"
        _ = await shelf.imports(title, al, "Swim", isrc=isrc)
        # The match path's MusicBrainz record of the same recording.
        _ = await shelf.imports(
            title, release, "Swim", isrc=isrc, connector_name="musicbrainz"
        )

    _ = await shelf.enrich(shelf.states(al), monkeypatch)

    assert shelf.musicbrainz.asked == [
        f"release {release}",
        f"group {shelf.group.mbid}",
    ]
    stored = (
        await db_session.execute(
            select(DBConnectorAlbum).where(
                DBConnectorAlbum.connector_album_identifier == release
            )
        )
    ).scalar_one()
    assert stored.family_identifier == shelf.group.mbid
    assert stored.barcode == "720642442524"


async def test_an_older_librarys_editions_become_the_oldest_album(
    db_session, shelf, monkeypatch
):
    """No format was stored, so only this run can tell that they are albums.

    MusicBrainz has the single of the title track too, under the same name. The
    run asks Spotify first, so it knows which of the two groups is meant.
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
    _ = await shelf.imports("Odessa", None, "Swim", connector_name="lastfm")
    kept, *gone = [album.id for album in await shelf.albums()]
    assert len(gone) == 2
    spotify = FakeSpotify(
        *shelf.states(plain, first).payloads.values(),
        *shelf.states(deluxe, second, title="Swim (Deluxe Edition)").payloads.values(),
    )

    result = await shelf.enrich(spotify, monkeypatch)

    assert result.summary_metrics.get("ambiguous") == 0
    assert result.summary_metrics.get("joined") == 2
    assert result.summary_metrics.get("shared_mbid") == 0
    assert not result.is_failure
    assert [album.id for album in await shelf.albums()] == [kept]
    repo = get_unit_of_work(db_session).get_album_repository()
    listed = await repo.get_album_tracks(kept, user_id=shelf.user_id)
    # The track that only names the album is on it by the end of the run.
    assert {t.track.title for t in listed} == {"Sun", "Kaili", "Bowls", "Odessa"}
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
        assert len(opened.tracks) == 4
    # An import of the edition finds it too.
    _ = await shelf.imports("Hannibal", deluxe, "Swim (Deluxe Edition)")
    assert [album.id for album in await shelf.albums()] == [kept]


async def test_the_release_their_tracks_are_on_joins_what_no_name_can(
    db_session, shelf, monkeypatch
):
    """OKNOTOK has a title of its own, and is a release of OK Computer.

    The second album comes after a run, and joins the one from before.
    """
    monkeypatch.setattr(
        shelf.musicbrainz,
        "group",
        evolve(shelf.group, edition_titles=("Swim", "Swim Again")),
    )

    async def _album_and_its_release(title: str, *tracks: str) -> None:
        album, release = f"al-{uuid7()}", str(uuid7())
        for track in tracks:
            isrc = f"USTST{uuid7().int % 10**7:07d}"
            _ = await shelf.imports(track, album, title, isrc=isrc)
            # The match path's MusicBrainz record of the same recording.
            _ = await shelf.imports(
                track, release, title, isrc=isrc, connector_name="musicbrainz"
            )

    await _album_and_its_release("Swim", "Sun", "Kaili")
    _ = await shelf.enrich(FakeSpotify(), monkeypatch)
    (kept,) = [album.id for album in await shelf.albums()]
    await _album_and_its_release("Swim Again", "Bowls", "Odessa")
    assert len(await shelf.albums()) == 2

    result = await shelf.enrich(FakeSpotify(), monkeypatch)

    assert result.summary_metrics.get("albums_processed") == 1
    assert result.summary_metrics.get("joined") == 1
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

    result = await shelf.enrich(FakeSpotify(), monkeypatch)

    assert [album.release_group_mbid for album in await shelf.albums()] == [
        shelf.group.mbid,
        single.mbid if has_single else None,
    ]
    assert result.summary_metrics.get("joined") == 0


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
    assert shelf.musicbrainz.asked == []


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
    assert shelf.musicbrainz.asked[0] == "search Swim by Caribou"
    assert album.release_group_mbid == shelf.group.mbid
    stored = (
        await get_unit_of_work(db_session)
        .get_album_repository()
        .get_album_by_id(album.id, user_id=shelf.user_id)
    )
    # Its artist is known, because one of its tracks is by the same one.
    assert [credit.credited_name for credit in stored.artists] == ["Caribou"]
    assert stored.artists[0].artist_id is not None


async def test_one_run_alone_puts_a_library_on_albums(db_session, shelf, monkeypatch):
    """Rows that a release before albums stored: a payload, and no album."""
    al = f"al-{uuid7()}"
    dump = {"album": {"id": al, "name": "Swim"}}
    track = await shelf.imports("Sun", None, "Swim", raw_metadata=dump)
    _ = await shelf.imports("Kaili", None, "Swim", connector_name="lastfm")
    assert await shelf.albums() == []

    result = await shelf.enrich(shelf.states(al, track), monkeypatch)

    assert result.summary_metrics.get("tracks_on_albums") == 2
    # The same run identifies the album that it made.
    (album,) = await shelf.albums()
    assert (album.title, album.release_group_mbid) == ("Swim", shelf.group.mbid)


async def test_an_unidentified_album_is_filled_and_leaves_the_queue(
    db_session, shelf, monkeypatch
):
    al = f"al-{uuid7()}"
    track = await shelf.imports("Sun", al, "Swim")
    shelf.musicbrainz.group = evolve(shelf.group, primary_credit="Nobody")

    result = await shelf.enrich(shelf.states(al, track), monkeypatch)

    (album,) = await shelf.albums()
    assert album.release_group_mbid is None
    assert album.enriched_at is not None
    assert result.summary_metrics.get("tracks_placed") == 1

    again = await shelf.enrich(shelf.states(al, track), monkeypatch)

    assert again.summary_metrics.get("albums_processed") == 0


async def test_a_window_the_database_refuses_leaves_the_queue_too(
    db_session, shelf, monkeypatch
):
    """A real SQL error: only a savepoint keeps the transaction usable."""
    _ = await shelf.imports("Sun", f"al-{uuid7()}", "Swim")
    shelf.musicbrainz.group = evolve(shelf.group, mbid="x" * 65)

    result = await shelf.enrich(FakeSpotify(), monkeypatch)

    (issue,) = result.resolution_failures
    assert "not written" in str(issue["reason"])
    (album,) = await shelf.albums()
    assert album.release_group_mbid is None
    assert album.enriched_at is not None
