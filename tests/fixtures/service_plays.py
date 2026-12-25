"""One play as each service states it, for the contract suite.

A connector that can import plays adds an entry for each mode that it declares.
``import_once`` runs its real importer over the payload, with only the network and
the stored sign-in replaced.
"""

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from attrs import define

from src.domain.repositories.play import PlayImporterProtocol, PlayImportRequest
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors.apple.models import (
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
    AppleMusicSongAttributes,
)
from src.infrastructure.connectors.lastfm.models import LastFMTrackEntry
from src.infrastructure.connectors.spotify.models import (
    SpotifyRecentlyPlayedResponse,
)
from tests.fixtures.connector_transport import FakeTokenStorage
from tests.fixtures.tenants import TEST_USER_ID

_PLAYED_AT = datetime.now(UTC) - timedelta(days=2)

type ImportOnce = Callable[
    [PlayImporterProtocol, UnitOfWorkProtocol, Path], Awaitable[object]
]


@define(frozen=True, slots=True)
class PlaySample:
    """A payload with one play, and the id that the ledger keeps its song under.

    The id is written out: it is part of the ledger's unique key, so a new spelling
    would import every play of every user once more.
    """

    identifier: str
    import_once: ImportOnce


async def _spotify_api(
    importer: PlayImporterProtocol, uow: UnitOfWorkProtocol, _: Path
) -> None:
    window = SpotifyRecentlyPlayedResponse.model_validate({
        "items": [
            {
                "track": {
                    "id": "4iV5W9uYEdYUVa79Axb7Rh",
                    "name": "Creep",
                    "artists": [{"id": "a1", "name": "Radiohead"}],
                    "duration_ms": 238_640,
                },
                "played_at": _PLAYED_AT.isoformat(),
            }
        ]
    })
    module = "src.infrastructure.connectors.spotify.recently_played_importer"
    with (
        patch.object(
            type(importer._client),
            "get_recently_played",
            AsyncMock(return_value=window),
        ),
        patch(f"{module}.require_connection", AsyncMock()),
    ):
        await importer.import_plays(uow, PlayImportRequest(), user_id=TEST_USER_ID)


async def _spotify_file(
    importer: PlayImporterProtocol, uow: UnitOfWorkProtocol, folder: Path
) -> None:
    export = folder / "export.json"
    export.write_text(
        json.dumps([
            {
                "ts": _PLAYED_AT.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "spotify_track_uri": "spotify:track:4iV5W9uYEdYUVa79Axb7Rh",
                "master_metadata_track_name": "Creep",
                "master_metadata_album_artist_name": "Radiohead",
                "master_metadata_album_album_name": "Pablo Honey",
                "ms_played": 238_640,
            }
        ])
    )
    request = PlayImportRequest(mode="file", file=export)
    await importer.import_plays(uow, request, user_id=TEST_USER_ID)


def _lastfm(request: PlayImportRequest) -> ImportOnce:
    async def _import(
        importer: PlayImporterProtocol, uow: UnitOfWorkProtocol, _: Path
    ) -> None:
        scrobble = LastFMTrackEntry.model_validate({
            "name": "Creep",
            "artist": {"name": "Radiohead"},
            "date": {"uts": str(int(_PLAYED_AT.timestamp()))},
        })
        importer._token_storage = FakeTokenStorage(token={"account_name": "ash"})
        client = type(importer.lastfm_connector._client)
        with (
            patch.object(
                client, "get_recent_tracks", AsyncMock(return_value=[scrobble])
            ),
            patch.object(
                client, "get_oldest_tracks", AsyncMock(return_value=[scrobble])
            ),
        ):
            await importer.import_plays(uow, request, user_id=TEST_USER_ID)

    return _import


async def _apple(
    importer: PlayImporterProtocol, uow: UnitOfWorkProtocol, _: Path
) -> None:
    song = AppleMusicSong(
        id="1440857781",
        attributes=AppleMusicSongAttributes(name="Creep", artist_name="Radiohead"),
    )
    # The feed has no times, so the first look only learns what is already there.
    windows = [
        AppleMusicRecentlyPlayedResponse(data=[], next=None),
        AppleMusicRecentlyPlayedResponse(data=[song], next=None),
    ]
    with patch.object(
        type(importer._client), "get_recently_played", AsyncMock(side_effect=windows)
    ):
        for _look in windows:
            await importer.import_plays(uow, PlayImportRequest(), user_id=TEST_USER_ID)


SERVICE_PLAYS: Mapping[tuple[str, str], PlaySample] = {
    ("spotify", "incremental"): PlaySample(
        "spotify:track:4iV5W9uYEdYUVa79Axb7Rh", _spotify_api
    ),
    ("spotify", "file"): PlaySample(
        "spotify:track:4iV5W9uYEdYUVa79Axb7Rh", _spotify_file
    ),
    ("lastfm", "incremental"): PlaySample(
        "Radiohead::Creep", _lastfm(PlayImportRequest())
    ),
    ("lastfm", "full"): PlaySample(
        "Radiohead::Creep", _lastfm(PlayImportRequest(mode="full"))
    ),
    ("apple", "incremental"): PlaySample("1440857781", _apple),
}
