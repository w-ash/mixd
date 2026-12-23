"""Album enrichment against the real album tables.

What a unit test cannot show: that an album an import minted, or an older
library's album with no cover and no positions, is identified and filled by
one run, and that the next run has nothing left to do for it.
"""

from collections.abc import Sequence
from uuid import uuid7

from attrs import evolve
import pytest
from sqlalchemy import select

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases.enrich_albums import (
    EnrichAlbumsCommand,
    EnrichAlbumsUseCase,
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
from tests.fixtures import TEST_USER_ID, make_connector_track


class FakeMusicBrainz:
    """One release group, and a record of what was asked."""

    def __init__(self, group: ReleaseGroup) -> None:
        self.group = group
        self.asked: list[str] = []

    async def search_release_groups(
        self, title: str, artist: str
    ) -> list[ReleaseGroup]:
        self.asked.append(f"search {title} by {artist}")
        return [self.group]

    async def lookup_release_group(self, mbid: str) -> ReleaseGroup:
        self.asked.append(f"group {mbid}")
        return self.group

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

    async def imports(self, title: str, album_id: str, album: str, **fields) -> str:
        """Import one Spotify track that states no cover and no position."""
        payload = make_connector_track(
            f"trk-{uuid7()}",
            title=title,
            artist="Caribou",
            connector_artist_identifier=f"ar-{self.user_id}",
            album=album,
            album_identifier=album_id,
            **fields,
        )
        connector = fields.pop("connector_name", "spotify")
        _ = await TrackResolutionService().ingest(
            connector, [payload], get_unit_of_work(self.session), user_id=self.user_id
        )
        await self.session.commit()
        return payload.connector_track_identifier

    def states(self, album_id: str, *tracks: str) -> FakeSpotify:
        return FakeSpotify(
            AlbumPayload(
                record=ConnectorAlbum(
                    "spotify",
                    album_id,
                    "Swim",
                    artists=(ConnectorArtistCredit("Caribou"),),
                    barcode="880319463921",
                    raw_metadata={"images": [{"url": "https://img/1", "width": 640}]},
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


async def test_two_albums_on_one_release_group_are_both_identified(
    db_session, shelf, monkeypatch
):
    _ = await shelf.imports("Sun", f"al-{uuid7()}", "Swim")
    _ = await shelf.imports("Kaili", f"al-{uuid7()}", "Swim (Deluxe Edition)")

    result = await shelf.enrich(FakeSpotify(), monkeypatch)

    albums = await shelf.albums()
    assert [album.release_group_mbid for album in albums] == [shelf.group.mbid] * 2
    assert result.summary_metrics.get("shared_mbid") == 1
    assert not result.is_failure
    held = (
        await db_session.execute(
            select(DBAlbumMapping.album_id).where(
                DBAlbumMapping.user_id == shelf.user_id,
                DBAlbumMapping.connector_name == "musicbrainz",
            )
        )
    ).scalars()
    assert list(held) == [albums[0].id]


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
