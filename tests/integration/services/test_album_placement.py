"""A track goes on the album that any of its services names, at the next import.

A reused track can have a primary Spotify record that names no album, and an
older record that does. A release before albums left such tracks on none.
"""

from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid7

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.services.connector_playlist_processing_service import (
    ConnectorPlaylistProcessingService,
)
from src.application.use_cases._shared.after_import import complete_after_import
from src.application.use_cases._shared.album_placement import place_library_tracks
from src.application.use_cases.import_likes import (
    ImportLikesCommand,
    ImportLikesUseCase,
)
from src.application.use_cases.import_play_history import (
    ImportTracksCommand,
    ImportTracksUseCase,
)
from src.domain.entities import (
    ConnectorAlbumPlacement,
    ConnectorArtistCredit,
    ConnectorTrack,
    Track,
)
from src.domain.entities.album_facts import AlbumFacts
from src.domain.entities.likes import LikedSong, LikesPage
from src.domain.repositories.connector import ConnectorMappingSpec
from src.domain.repositories.play import PlayImportRequest
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors.spotify.play_resolver import (
    SpotifyConnectorPlayResolver,
)
from src.infrastructure.services.play_import_registry import PlayImportServiceRegistry
from tests.fixtures import (
    TEST_USER_ID,
    make_connector_playlist,
    make_connector_playlist_item,
    make_connector_track,
    make_track,
)
from tests.fixtures.db_seeds import read_album_placements
from tests.fixtures.factories import write_spotify_export
from tests.fixtures.tenants import PREDICATE

_RADIOHEAD = (
    ConnectorArtistCredit(
        credited_name="Radiohead", connector_artist_identifier="radiohead"
    ),
)


async def _track(
    uow: UnitOfWorkProtocol, title: str = "Airbag", album: str | None = "OK Computer"
) -> Track:
    return await uow.get_track_repository().save_track(
        make_track(title=title, artist="Radiohead", album=album, duration_ms=284_000)
    )


async def _record(
    uow: UnitOfWorkProtocol,
    track: Track,
    album: str | None,
    *,
    confidence: int = 100,
    primary: bool = False,
) -> str:
    """Map a Spotify record to the track, which names ``album`` or none."""
    identifier = f"trk-{uuid7()}"
    _ = await uow.get_connector_repository().map_tracks_to_connectors([
        ConnectorMappingSpec(
            track=track,
            connector="spotify",
            connector_id=identifier,
            match_method="direct_import" if album else "canonical_reuse",
            confidence=confidence,
            credits=_RADIOHEAD,
            album=ConnectorAlbumPlacement(
                album_identifier=f"id of {album}",
                title=album,
                artists=_RADIOHEAD,
                facts=AlbumFacts(format="album"),
                disc_number=None,
                track_number=None,
            )
            if album
            else None,
            primary=primary,
        )
    ])
    return identifier


def _payload(identifier: str, title: str) -> ConnectorTrack:
    """What Spotify says about a track when an import reads it."""
    return make_connector_track(
        identifier,
        title=title,
        artist="Radiohead",
        album="OK Computer",
        album_identifier="id of OK Computer",
    )


async def _minted(session: AsyncSession) -> list[str]:
    return list(
        await session.scalars(sa.text("SELECT title FROM albums ORDER BY title"))
    )


class TestWhichRecordDecides:
    async def test_another_record_decides_when_the_primary_names_no_album(
        self, db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
    ):
        for title in ("Airbag", "Lucky"):
            track = await _track(real_unit_of_work, title)
            _ = await _record(real_unit_of_work, track, "OK Computer")
            _ = await _record(real_unit_of_work, track, None, primary=True)

        assert await place_library_tracks(real_unit_of_work, user_id=TEST_USER_ID) == 2
        assert await read_album_placements(db_session) == {
            "Airbag": "OK Computer",
            "Lucky": "OK Computer",
        }
        assert await _minted(db_session) == ["OK Computer"]

        # A second run has nothing to do.
        assert await place_library_tracks(real_unit_of_work, user_id=TEST_USER_ID) == 0
        assert await _minted(db_session) == ["OK Computer"]

    async def test_a_primary_that_names_an_album_wins(
        self, db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
    ):
        """Even over a surer record on the album that the track itself names."""
        track = await _track(real_unit_of_work)
        _ = await _record(real_unit_of_work, track, "OK Computer", confidence=100)
        _ = await _record(
            real_unit_of_work, track, "Best Of", confidence=80, primary=True
        )

        assert await place_library_tracks(real_unit_of_work, user_id=TEST_USER_ID) == 1
        assert await read_album_placements(db_session) == {"Airbag": "Best Of"}
        assert await _minted(db_session) == ["Best Of"]

    @pytest.mark.parametrize(
        ("own_name", "expected"),
        [
            # The name that the track shows, whatever the case.
            ("ok computer", "OK Computer"),
            # The name fits neither, so the surer record.
            ("Airbag / How Am I Driving?", "Best Of"),
            (None, "Best Of"),
        ],
    )
    async def test_of_two_others_the_tracks_own_album_name_then_the_surer_one(
        self,
        db_session: AsyncSession,
        real_unit_of_work: UnitOfWorkProtocol,
        own_name: str | None,
        expected: str,
    ):
        track = await _track(real_unit_of_work, album=own_name)
        _ = await _record(real_unit_of_work, track, "OK Computer", confidence=85)
        _ = await _record(real_unit_of_work, track, "Best Of", confidence=95)
        _ = await _record(real_unit_of_work, track, None, primary=True)

        assert await place_library_tracks(real_unit_of_work, user_id=TEST_USER_ID) == 1
        assert await read_album_placements(db_session) == {"Airbag": expected}
        assert await _minted(db_session) == [expected]

    @pytest.mark.owner_role(PREDICATE)
    async def test_another_users_record_decides_nothing(
        self, db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
    ):
        track = await _track(real_unit_of_work)
        theirs = await _record(real_unit_of_work, track, "OK Computer")
        _ = await _record(real_unit_of_work, track, None, primary=True)
        _ = await db_session.execute(
            sa.text(
                "UPDATE track_mappings SET user_id = 'a-stranger' "
                "WHERE connector_track_id = (SELECT id FROM connector_tracks "
                "WHERE connector_track_identifier = :theirs)"
            ),
            {"theirs": theirs},
        )
        db_session.expire_all()

        for user_id in (TEST_USER_ID, "a-stranger"):
            assert await place_library_tracks(real_unit_of_work, user_id=user_id) == 0
        assert await read_album_placements(db_session) == {"Airbag": None}


class TestAnImportPlacesTheTracks:
    async def test_a_play_import_that_reuses_a_track(
        self,
        db_session: AsyncSession,
        real_unit_of_work: UnitOfWorkProtocol,
        tmp_path: Path,
    ):
        """The export's id is new, so the reuse step maps it with no album."""
        track = await _track(real_unit_of_work)
        _ = await _record(real_unit_of_work, track, "OK Computer", primary=True)

        with patch.object(
            PlayImportServiceRegistry,
            "create_play_resolver",
            AsyncMock(return_value=SpotifyConnectorPlayResolver(AsyncMock())),
        ):
            result = await ImportTracksUseCase().execute(
                ImportTracksCommand(
                    user_id=TEST_USER_ID,
                    service="spotify",
                    request=PlayImportRequest(
                        mode="file",
                        file=write_spotify_export(
                            tmp_path / "Streaming_History_Audio_2024.json",
                            title="Airbag",
                            artist="Radiohead",
                            album="OK Computer",
                            ms_played=284_000,
                        ),
                    ),
                ),
                real_unit_of_work,
            )

        assert not result.is_failure
        primary = await db_session.execute(
            sa.text(
                "SELECT m.match_method, ct.connector_album_id FROM track_mappings m "
                "JOIN connector_tracks ct ON ct.id = m.connector_track_id "
                "WHERE m.is_primary"
            )
        )
        assert [tuple(row) for row in primary] == [("canonical_reuse", None)]
        assert await read_album_placements(db_session) == {"Airbag": "OK Computer"}

    @pytest.mark.usefixtures("signed_in")
    async def test_a_likes_import_of_a_track_that_the_library_has(
        self, db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
    ):
        """One liked record names no album, and neither does its payload."""
        track = await _track(real_unit_of_work)
        _ = await _record(real_unit_of_work, track, "OK Computer")
        known = await _record(real_unit_of_work, track, None, primary=True)
        lucky = await _track(real_unit_of_work, "Lucky", album=None)
        payload = _payload(await _record(real_unit_of_work, lucky, None), "Lucky")
        spotify = AsyncMock()
        spotify.get_likes.return_value = LikesPage([
            LikedSong(make_connector_track(known)),
            LikedSong(payload),
        ])

        with patch(
            "src.application.use_cases.import_likes.resolve_likes_reader",
            return_value=spotify,
        ):
            _ = await ImportLikesUseCase().execute(
                ImportLikesCommand(user_id=TEST_USER_ID, connector="spotify"),
                real_unit_of_work,
            )

        assert await read_album_placements(db_session) == {
            "Airbag": "OK Computer",
            "Lucky": "OK Computer",
        }

    async def test_a_playlist_import_of_a_track_that_the_library_has(
        self, db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
    ):
        """The playlist's payload names the album, and no stored record does."""
        track = await _track(real_unit_of_work)
        known = await _record(real_unit_of_work, track, None, primary=True)
        spotify = Mock()
        spotify.convert_track_to_connector.return_value = _payload(known, "Airbag")

        with patch(
            "src.application.use_cases._shared.connector_resolver."
            "resolve_track_conversion_connector",
            return_value=spotify,
        ):
            playlist = (
                await ConnectorPlaylistProcessingService().process_connector_playlist(
                    make_connector_playlist(
                        items=[
                            make_connector_playlist_item(
                                known, extras={"full_track_data": {"id": known}}
                            )
                        ]
                    ),
                    real_unit_of_work,
                    user_id=TEST_USER_ID,
                )
            )

        assert [entry.track and entry.track.id for entry in playlist.entries] == [
            track.id
        ]
        assert await read_album_placements(db_session) == {"Airbag": "OK Computer"}

    async def test_a_track_that_only_names_an_album_joins_one_that_a_service_has(
        self, db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol
    ):
        """Also when no other track is left to place. A name makes no album."""
        track = await _track(real_unit_of_work)
        _ = await _record(real_unit_of_work, track, "OK Computer")
        assert await place_library_tracks(real_unit_of_work, user_id=TEST_USER_ID) == 1
        _ = await _track(real_unit_of_work, "Lucky")
        _ = await _track(real_unit_of_work, "Idioteque", album="Kid A")

        await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

        assert await read_album_placements(db_session) == {
            "Airbag": "OK Computer",
            "Lucky": "OK Computer",
            "Idioteque": None,
        }
        assert await _minted(db_session) == ["OK Computer"]
