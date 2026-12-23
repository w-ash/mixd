"""Import mints albums from the album ids its payloads carry.

Through both entry points: ``TrackResolutionService`` (likes, playlists) and an
inward resolver (plays). In the transaction of the track write, and with no
network.
"""

from unittest.mock import AsyncMock
from uuid import UUID, uuid7

import pytest
from sqlalchemy import func, select

from src.application.services.track_resolution import TrackResolutionService
from src.domain.entities import ConnectorArtistCredit, ConnectorTrack
from src.infrastructure.connectors.spotify.client import SpotifyTracksFetch
from src.infrastructure.connectors.spotify.inward_resolver import (
    SpotifyInwardResolver,
)
from src.infrastructure.connectors.spotify.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyExternalIds,
)
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumArtist,
    DBAlbumMapping,
    DBConnectorAlbum,
    DBConnectorTrack,
    DBResolutionEvent,
    DBTrack,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID, make_connector_track, make_spotify_track
from tests.fixtures.tenants import acting_as


@pytest.fixture
def user_id() -> str:
    return TEST_USER_ID


def _payload(
    title: str, album_id: str | None, album: str, *, artist: str = "Caribou"
) -> ConnectorTrack:
    return make_connector_track(
        f"trk-{uuid7()}",
        title=title,
        artist=artist,
        connector_artist_identifier=f"ar-{artist}",
        album=album,
        album_identifier=album_id,
        album_artists=(
            ConnectorArtistCredit(
                credited_name=artist, connector_artist_identifier=f"ar-{artist}"
            ),
        ),
        disc_number=1,
        track_number=1,
    )


async def _ingest(session, user_id: str, *payloads: ConnectorTrack) -> list[UUID]:
    tracks = await TrackResolutionService().ingest(
        "spotify", payloads, get_unit_of_work(session), user_id=user_id
    )
    return [track.id for track in tracks]


async def _placements(session, user_id: str) -> dict[str, str | None]:
    """Track title to album title."""
    rows = await session.execute(
        select(DBTrack.title, DBAlbum.title)
        .outerjoin(DBAlbum, DBAlbum.id == DBTrack.album_id)
        .where(DBTrack.user_id == user_id)
    )
    return dict(rows.all())


async def _counts(session, user_id: str) -> list[int]:
    """Albums, their mappings, and their accept events."""
    return [
        await session.scalar(select(func.count()).select_from(model).where(*criteria))
        for model, criteria in (
            (DBAlbum, [DBAlbum.user_id == user_id]),
            (DBAlbumMapping, [DBAlbumMapping.user_id == user_id]),
            (
                DBResolutionEvent,
                [
                    DBResolutionEvent.user_id == user_id,
                    DBResolutionEvent.entity_kind == "album",
                ],
            ),
        )
    ]


class TestTrackIngest:
    async def test_an_import_mints_the_album_credits_it_and_places_its_tracks(
        self, db_session, user_id
    ):
        al = f"al-{uuid7()}"
        _ = await _ingest(
            db_session,
            user_id,
            _payload("Odessa", al, "Swim (Deluxe Edition)"),
            _payload("Sun", al, "Swim (Deluxe Edition)"),
        )

        assert await _placements(db_session, user_id) == {
            "Odessa": "Swim",
            "Sun": "Swim",
        }
        # The album's credit names the artist minted in the same import.
        credit = (
            await db_session.execute(
                select(DBAlbumArtist).where(DBAlbumArtist.user_id == user_id)
            )
        ).scalar_one()
        assert credit.credited_name == "Caribou"
        assert credit.artist_id is not None
        # The edition's own title stays on the service's record.
        record = (
            await db_session.execute(
                select(DBConnectorAlbum).where(
                    DBConnectorAlbum.connector_album_identifier == al
                )
            )
        ).scalar_one()
        assert record.title == "Swim (Deluxe Edition)"
        linked = select(func.count()).where(
            DBConnectorTrack.connector_album_id == record.id
        )
        assert await db_session.scalar(linked) == 2

    async def test_a_second_import_changes_nothing(self, db_session, user_id):
        payload = _payload("Odessa", f"al-{uuid7()}", "Swim")
        _ = await _ingest(db_session, user_id, payload)
        db_session.expire_all()

        _ = await _ingest(db_session, user_id, payload)

        assert await _counts(db_session, user_id) == [1, 1, 1]

    async def test_a_later_track_joins_the_album_its_id_is_mapped_to(
        self, db_session, user_id
    ):
        al = f"al-{uuid7()}"
        _ = await _ingest(db_session, user_id, _payload("Odessa", al, "Swim"))
        db_session.expire_all()

        _ = await _ingest(db_session, user_id, _payload("Sun", al, "Swim"))

        assert await _placements(db_session, user_id) == {
            "Odessa": "Swim",
            "Sun": "Swim",
        }
        assert (await _counts(db_session, user_id))[0] == 1

    async def test_a_re_recording_is_an_album_of_its_own(self, db_session, user_id):
        _ = await _ingest(
            db_session,
            user_id,
            _payload("Style", f"al-{uuid7()}", "1989", artist="Taylor Swift"),
            _payload(
                "Style (Taylor's Version)",
                f"al-{uuid7()}",
                "1989 (Taylor's Version)",
                artist="Taylor Swift",
            ),
        )

        assert set((await _placements(db_session, user_id)).values()) == {
            "1989",
            "1989 (Taylor's Version)",
        }

    async def test_a_payload_without_an_album_id_mints_none(self, db_session, user_id):
        _ = await _ingest(db_session, user_id, _payload("Odessa", None, "Swim"))

        assert await _placements(db_session, user_id) == {"Odessa": None}

    async def test_two_users_keep_albums_of_their_own(self, db_session, user_id):
        al = f"al-{uuid7()}"
        other = f"{user_id}-other"

        _ = await _ingest(db_session, user_id, _payload("Odessa", al, "Swim"))
        async with acting_as(db_session, other):
            _ = await _ingest(db_session, other, _payload("Odessa", al, "Swim"))
            assert await _counts(db_session, other) == [1, 1, 1]

        assert await _counts(db_session, user_id) == [1, 1, 1]


class TestInwardResolver:
    async def test_a_spotify_play_mints_its_album(self, db_session, user_id):
        sp, al = f"sp-{uuid7()}", f"al-{uuid7()}"
        artist = SpotifyArtist(id=f"ar-{uuid7()}", name="Caribou")
        connector = AsyncMock()
        connector.get_tracks_by_ids.return_value = SpotifyTracksFetch(
            tracks={
                sp: make_spotify_track(
                    sp,
                    "Odessa",
                    artists=[artist],
                    album=SpotifyAlbum(id=al, name="Swim", artists=[artist]),
                )
            }
        )

        _ = await SpotifyInwardResolver(
            spotify_connector=connector
        ).resolve_to_canonical_tracks(
            [sp], get_unit_of_work(db_session), user_id=user_id
        )

        assert await _placements(db_session, user_id) == {"Odessa": "Swim"}

    async def test_a_chunk_written_one_by_one_mints_no_album_without_a_track(
        self, db_session, user_id, monkeypatch
    ):
        """Two ids of one recording, each on an album of its own.

        The second write reuses the track that the first one has just put on an
        album, through a copy that still says it is on none.
        """
        on_album, on_single = f"sp-{uuid7()}", f"sp-{uuid7()}"
        artist = SpotifyArtist(id=f"ar-{uuid7()}", name="Caribou")
        isrc = SpotifyExternalIds(isrc=f"USTST{uuid7().int % 10**7:07d}")
        connector = AsyncMock()
        connector.get_tracks_by_ids.return_value = SpotifyTracksFetch(
            tracks={
                sp: make_spotify_track(
                    sp,
                    "Odessa",
                    artists=[artist],
                    album=SpotifyAlbum(id=f"al-{sp}", name=title, artists=[artist]),
                    external_ids=isrc,
                )
                for sp, title in ((on_album, "Swim"), (on_single, "Odessa"))
            }
        )
        persist = SpotifyInwardResolver._persist_planned_bulk

        async def _refuses_a_batch(self, writes, *args, **kwargs):
            if len(writes) > 1:
                raise ValueError("bad row")
            return await persist(self, writes, *args, **kwargs)

        monkeypatch.setattr(
            SpotifyInwardResolver, "_persist_planned_bulk", _refuses_a_batch
        )

        resolved, _ = await SpotifyInwardResolver(
            spotify_connector=connector
        ).resolve_to_canonical_tracks(
            [on_album, on_single], get_unit_of_work(db_session), user_id=user_id
        )

        assert resolved[on_album].id == resolved[on_single].id
        # The resolver decides which id goes first. The track's album is the only one.
        (placed,) = (await _placements(db_session, user_id)).values()
        assert placed in {"Swim", "Odessa"}
        assert (await _counts(db_session, user_id))[:2] == [1, 1]
