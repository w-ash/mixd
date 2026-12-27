"""The album side of the connector-track write path.

Every ``connector_tracks`` write that states an album ensures the
``connector_albums`` record and its credits, and stores the link and the
position on the track. A write that states no album, or only part of one,
leaves what an earlier write stored.
"""

from uuid import UUID, uuid7

from sqlalchemy import select, update

from src.domain.entities import ConnectorAlbumPlacement, ConnectorArtistCredit
from src.domain.entities.album_facts import AlbumFacts
from src.domain.repositories.connector import ConnectorMappingSpec
from src.infrastructure.connectors.spotify.conversions import (
    convert_spotify_track_to_connector,
)
from src.infrastructure.persistence.database.models import (
    DBConnectorAlbum,
    DBConnectorAlbumArtist,
    DBConnectorArtist,
    DBConnectorTrack,
)
from tests.fixtures import TEST_USER_ID, make_connector_track, make_track


def _key(prefix: str = "sp") -> str:
    return f"{prefix}-{uuid7()}"


def _payload(key: str, album: dict[str, object] | None, disc: int, track: int):
    """A Spotify API payload, through the real conversion."""
    return convert_spotify_track_to_connector({
        "id": key,
        "name": "Electioneering",
        "artists": [{"id": f"{key}-a1", "name": "Radiohead"}],
        "album": album,
        "disc_number": disc,
        "track_number": track,
    })


async def _placement(
    session, connector: str, identifier: str
) -> tuple[str | None, int | None, int | None]:
    """``(service album id, disc, track)`` as stored on one connector track."""
    result = await session.execute(
        select(
            DBConnectorAlbum.connector_album_identifier,
            DBConnectorTrack.disc_number,
            DBConnectorTrack.track_number,
        )
        .select_from(DBConnectorTrack)
        .outerjoin(
            DBConnectorAlbum, DBConnectorAlbum.id == DBConnectorTrack.connector_album_id
        )
        .where(
            DBConnectorTrack.connector_name == connector,
            DBConnectorTrack.connector_track_identifier == identifier,
        )
    )
    return tuple(result.one())


async def _album(session, identifier: str) -> DBConnectorAlbum:
    result = await session.execute(
        select(DBConnectorAlbum)
        .where(DBConnectorAlbum.connector_album_identifier == identifier)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


async def _album_credits(session, album_id: UUID) -> list[tuple[int, str, str | None]]:
    """``(position, credited name, service artist id)`` per album credit row."""
    result = await session.execute(
        select(
            DBConnectorAlbumArtist.position,
            DBConnectorAlbumArtist.credited_name,
            DBConnectorArtist.connector_artist_identifier,
        )
        .outerjoin(
            DBConnectorArtist,
            DBConnectorArtist.id == DBConnectorAlbumArtist.connector_artist_id,
        )
        .where(DBConnectorAlbumArtist.connector_album_id == album_id)
        .order_by(DBConnectorAlbumArtist.position)
    )
    return [tuple(row) for row in result]


class TestPayloadsStoreTheirAlbum:
    async def test_two_tracks_share_one_album_record(
        self, db_session, real_connector_repository
    ):
        repo = real_connector_repository
        first, second, album = _key(), _key(), _key("alb")
        # The album artist is on neither track.
        dump = {
            "id": album,
            "name": "OK Computer (Collector's Edition)",
            "artists": [{"id": f"{album}-a", "name": "On A Friday"}],
        }

        stored = await repo.upsert_connector_tracks(
            "spotify", [_payload(first, dump, 1, 8), _payload(second, dump, 2, 3)]
        )

        assert await _placement(db_session, "spotify", first) == (album, 1, 8)
        assert await _placement(db_session, "spotify", second) == (album, 2, 3)
        record = await _album(db_session, album)
        assert record.title == "OK Computer (Collector's Edition)"
        assert await _album_credits(db_session, record.id) == [
            (0, "On A Friday", f"{album}-a")
        ]
        # The entity handed back and a fresh read both name the album.
        loaded = await repo.get_connector_track_by_id(stored[first].id)
        for track in (stored[first], loaded):
            assert (track.album_identifier, track.disc_number, track.track_number) == (
                album,
                1,
                8,
            )

    async def test_the_latest_payload_is_the_records_title_and_cover(
        self, db_session, real_connector_repository
    ):
        repo = real_connector_repository
        album = _key("alb")
        old = {"id": album, "name": "KID A"}
        latest = {
            "id": album,
            "name": "Kid A",
            "album_type": "album",
            "release_date": "2000-10",
            "images": [{"url": "u", "width": 640}],
        }
        _ = await repo.upsert_connector_tracks("spotify", [_payload(_key(), old, 1, 1)])
        await db_session.execute(
            update(DBConnectorAlbum)
            .where(DBConnectorAlbum.connector_album_identifier == album)
            .values(barcode="724352977529")
        )

        _ = await repo.upsert_connector_tracks(
            "spotify", [_payload(_key(), latest, 1, 2)]
        )

        # A payload that states less comes in last.
        stale = {"id": album, "name": "Kid A"}
        _ = await repo.upsert_connector_tracks(
            "spotify", [_payload(_key(), stale, 1, 3)]
        )

        record = await _album(db_session, album)
        assert record.title == "Kid A"
        assert (record.format, record.release_date, record.covers) == (
            "album",
            "2000-10",
            [{"url": "u", "width": 640}],
        )
        # Enrichment's own column survives the import.
        assert record.barcode == "724352977529"

    async def test_a_move_to_another_edition_takes_its_position(
        self, db_session, real_connector_repository
    ):
        key, old, new = _key(), _key("alb"), _key("alb")
        for album, disc, track in ((old, 2, 9), (new, 1, 3)):
            _ = await real_connector_repository.upsert_connector_tracks(
                "spotify", [_payload(key, {"id": album, "name": "X"}, disc, track)]
            )

        assert await _placement(db_session, "spotify", key) == (new, 1, 3)


class TestAnAbsentAlbumClearsNothing:
    async def _store(self, repo, key: str, album: str) -> None:
        dump = {
            "id": album,
            "name": "OK Computer",
            "artists": [{"id": f"{album}-a", "name": "Radiohead"}],
        }
        _ = await repo.upsert_connector_tracks("spotify", [_payload(key, dump, 2, 8)])

    async def _spec(
        self, track_repo, key: str, album: ConnectorAlbumPlacement | None
    ) -> ConnectorMappingSpec:
        track = await track_repo.save_track(
            make_track(user_id=TEST_USER_ID, title="Electioneering")
        )
        return ConnectorMappingSpec(
            track=track,
            connector="spotify",
            connector_id=key,
            match_method="direct_import",
            confidence=100,
            album=album,
        )

    async def test_a_payload_with_no_album(self, db_session, real_connector_repository):
        key, album = _key(), _key("alb")
        await self._store(real_connector_repository, key, album)

        stored = await real_connector_repository.upsert_connector_tracks(
            "spotify", [make_connector_track(key)]
        )

        assert await _placement(db_session, "spotify", key) == (album, 2, 8)
        assert stored[key].album_identifier == album

    async def test_a_dump_that_names_the_album_and_no_position(
        self, db_session, real_connector_repository
    ):
        """Playlist items stored before the position was dumped look like this."""
        key, album = _key(), _key("alb")
        await self._store(real_connector_repository, key, album)

        _ = await real_connector_repository.upsert_connector_tracks(
            "spotify",
            [make_connector_track(key, album="OK Computer", album_identifier=album)],
        )

        assert await _placement(db_session, "spotify", key) == (album, 2, 8)
        record = await _album(db_session, album)
        assert await _album_credits(db_session, record.id) == [
            (0, "Radiohead", f"{album}-a")
        ]

    async def test_a_names_only_ensure(self, db_session, real_connector_repository):
        key, album = _key(), _key("alb")
        await self._store(real_connector_repository, key, album)

        _ = await real_connector_repository.ensure_connector_tracks(
            "spotify", [{"connector_id": key, "title": "T", "artists": ["Radiohead"]}]
        )

        assert await _placement(db_session, "spotify", key) == (album, 2, 8)

    async def test_a_mapping_spec_with_no_album(
        self, db_session, real_connector_repository, real_track_repository
    ):
        key, album = _key(), _key("alb")
        await self._store(real_connector_repository, key, album)

        _ = await real_connector_repository.map_tracks_to_connectors([
            await self._spec(real_track_repository, key, None)
        ])

        assert await _placement(db_session, "spotify", key) == (album, 2, 8)

    async def test_a_placement_stating_only_the_album_id(
        self, db_session, real_connector_repository, real_track_repository
    ):
        """No title, so there is no record to make and nothing to link."""
        key, album = _key(), _key("alb")
        await self._store(real_connector_repository, key, album)
        placement = ConnectorAlbumPlacement(
            album_identifier=_key("alb"),
            title=None,
            artists=(),
            facts=AlbumFacts(),
            disc_number=None,
            track_number=None,
        )

        _ = await real_connector_repository.map_tracks_to_connectors([
            await self._spec(real_track_repository, key, placement)
        ])

        assert await _placement(db_session, "spotify", key) == (album, 2, 8)
        record = await _album(db_session, album)
        assert await _album_credits(db_session, record.id) == [
            (0, "Radiohead", f"{album}-a")
        ]


class TestMappingSpecsStoreTheirAlbum:
    async def test_a_spec_with_a_placement_links_and_credits_the_album(
        self, db_session, real_connector_repository, real_track_repository
    ):
        key, album = _key("td"), _key("alb")
        track = await real_track_repository.save_track(
            make_track(user_id=TEST_USER_ID, title="Safe From Harm")
        )

        _ = await real_connector_repository.map_tracks_to_connectors([
            ConnectorMappingSpec(
                track=track,
                connector="tidal",
                connector_id=key,
                match_method="direct_import",
                confidence=100,
                album=ConnectorAlbumPlacement(
                    album_identifier=album,
                    title="Blue Lines",
                    artists=(ConnectorArtistCredit(credited_name="Massive Attack"),),
                    facts=AlbumFacts(),
                    disc_number=None,
                    track_number=1,
                ),
            )
        ])

        assert await _placement(db_session, "tidal", key) == (album, None, 1)
        record = await _album(db_session, album)
        assert (record.title, record.covers) == ("Blue Lines", None)
        assert await _album_credits(db_session, record.id) == [
            (0, "Massive Attack", None)
        ]
