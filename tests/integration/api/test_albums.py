"""Integration tests for the album API endpoints.

Full request -> route -> use case -> DB -> response, on a fresh database per
test. The client fixture drops the task that ``POST /albums/enrich`` starts, so one
test runs that task itself.
"""

import asyncio
import contextvars
from unittest.mock import AsyncMock
from uuid import UUID, uuid7

import httpx2
import pytest

from src.application.runner import execute_use_case
import src.application.use_cases.enrich_albums as enrich_albums_mod
from src.config.constants import SSEConstants
from src.domain.entities.album import ConnectorAlbum, ConnectorAlbumPlacement
from src.domain.entities.artist import Artist
from src.domain.entities.track import ArtistCredit
from src.domain.matching.album_enrichment import AlbumPayloads, ReleaseGroup
from src.domain.repositories.connector import ConnectorMappingSpec
from src.infrastructure.persistence.database.user_context import (
    get_current_user_id_from_context,
)
from src.infrastructure.persistence.unit_of_work import DatabaseUnitOfWork
import src.interface.api.services.sse_operations as sse_operations_mod
from tests.fixtures import TEST_USER_ID, make_album, make_track, put_in_library

_COVER = "https://img/640"


async def _add_album(
    title: str,
    *titles: str,
    artist: str = "Caribou",
    artist_id: UUID | None = None,
    user_id: str = TEST_USER_ID,
    in_library: bool = True,
) -> UUID:
    """Save an album whose tracks its Spotify edition lists in reverse order."""
    credit = ArtistCredit(credited_name=artist, artist_id=artist_id)
    album = make_album(title, user_id=user_id, artists=[credit])
    edition = f"al-{uuid7()}"

    async def _save(uow) -> UUID:
        async with uow:
            albums = uow.get_album_repository()
            await albums.save_albums([album])
            connectors = uow.get_album_connector_repository()
            stored = await connectors.upsert_records(
                "spotify",
                [
                    ConnectorAlbum(
                        connector_name="spotify",
                        connector_album_identifier=edition,
                        title=f"{title} (Deluxe)",
                        artists=(),
                        raw_metadata={
                            "images": [{"url": _COVER, "width": 640, "height": 640}]
                        },
                    )
                ],
            )
            await connectors.claim_mappings([
                {
                    "user_id": user_id,
                    "album_id": album.id,
                    "connector_album_id": stored[edition].id,
                    "connector_name": "spotify",
                    "match_method": "direct_import",
                    "confidence": 100,
                }
            ])
            tracks = await uow.get_track_repository().save_tracks([
                make_track(title=name, artist=artist, user_id=user_id)
                for name in titles
            ])
            await albums.set_track_albums(
                {track.id: album.id for track in tracks}, user_id=user_id
            )
            if tracks:
                await uow.get_connector_repository().map_tracks_to_connectors([
                    ConnectorMappingSpec(
                        track=track,
                        connector="spotify",
                        connector_id=f"trk-{uuid7()}",
                        match_method="direct_import",
                        confidence=100,
                        album=ConnectorAlbumPlacement(
                            album_identifier=edition,
                            title=f"{title} (Deluxe)",
                            artists=(),
                            raw_metadata={},
                            disc_number=1,
                            track_number=len(tracks) - index,
                        ),
                    )
                    for index, track in enumerate(tracks)
                ])
            if in_library:
                await put_in_library(uow, *(t.id for t in tracks), user_id=user_id)
            await uow.commit()
            return album.id

    return await execute_use_case(_save, user_id=user_id)


async def _add_artist(name: str) -> UUID:
    artist = Artist(name=name, user_id=TEST_USER_ID)

    async def _save(uow) -> UUID:
        async with uow:
            await uow.get_artist_repository().save_artists([artist])
            await uow.commit()
            return artist.id

    return await execute_use_case(_save, user_id=TEST_USER_ID)


async def _titles(client: httpx2.AsyncClient, **params: str) -> list[str]:
    body = (await client.get("/api/v1/albums", params=params)).json()
    return [album["title"] for album in body["data"]]


class TestListAlbumsEndpoint:
    """GET /api/v1/albums."""

    async def test_a_row_carries_its_counts_services_and_cover(
        self, client: httpx2.AsyncClient
    ) -> None:
        album_id = await _add_album("Swim", "Odessa", "Sun")

        response = await client.get("/api/v1/albums")

        assert response.status_code == 200
        body = response.json()
        assert (body["total"], body["limit"], body["offset"]) == (1, 50, 0)
        assert body["next_cursor"] is None
        assert body["data"] == [
            {
                "id": str(album_id),
                "title": "Swim",
                "artists": [{"name": "Caribou", "artist_id": None}],
                "is_various": False,
                "album_type": None,
                "secondary_types": [],
                "release_date": None,
                "release_group_mbid": None,
                "cover_url": _COVER,
                "track_count": 2,
                "play_count": 0,
                "connectors": ["spotify"],
            }
        ]

    async def test_search_artist_filter_and_sort(
        self, client: httpx2.AsyncClient
    ) -> None:
        caribou = await _add_artist("Caribou")
        await _add_album("Swim", "Odessa", "Sun", artist_id=caribou)
        await _add_album("Our Love", "Silver", "Mars", "Dive", artist_id=caribou)
        await _add_album("Jiaolong", "Ne Noya", artist="Daphni")

        assert await _titles(client, search="daph") == ["Jiaolong"]
        assert await _titles(client, artist_id=str(caribou), sort="title_asc") == [
            "Our Love",
            "Swim",
        ]
        by_count = await _titles(client, sort="track_count_desc")
        assert by_count == ["Our Love", "Swim", "Jiaolong"]

    async def test_the_cursor_reaches_every_album_one_time(
        self, client: httpx2.AsyncClient
    ) -> None:
        for title in ("Andorra", "Suddenly", "Swim"):
            await _add_album(title, f"{title}, track 1")

        first = (
            await client.get("/api/v1/albums", params={"sort": "title_asc", "limit": 2})
        ).json()
        second = (
            await client.get(
                "/api/v1/albums",
                params={
                    "sort": "title_asc",
                    "limit": 2,
                    "cursor": first["next_cursor"],
                },
            )
        ).json()

        assert first["total"] == 3
        assert [a["title"] for a in first["data"]] == ["Andorra", "Suddenly"]
        assert [a["title"] for a in second["data"]] == ["Swim"]
        assert (second["total"], second["next_cursor"]) == (None, None)

    async def test_an_unknown_sort_is_rejected(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get("/api/v1/albums", params={"sort": "loudest"})

        assert response.status_code == 422


class TestAlbumDetailEndpoint:
    """GET /api/v1/albums/{id}."""

    async def test_gives_the_tracks_in_the_editions_order(
        self, client: httpx2.AsyncClient
    ) -> None:
        album_id = await _add_album("Swim", "Sun", "Odessa")

        response = await client.get(f"/api/v1/albums/{album_id}")

        assert response.status_code == 200
        body = response.json()
        assert (body["title"], body["track_count"]) == ("Swim", 2)
        assert body["cover_url"] == _COVER
        assert [
            (t["disc_number"], t["track_number"], t["track"]["title"])
            for t in body["tracks"]
        ] == [(1, 1, "Odessa"), (1, 2, "Sun")]
        assert body["tracks"][0]["track"]["album_id"] == str(album_id)
        (mapping,) = body["connector_mappings"]
        assert mapping["title"] == "Swim (Deluxe)"
        assert mapping["external_url"] == (
            "https://open.spotify.com/album/" + mapping["connector_album_identifier"]
        )

    async def test_an_album_with_no_library_track_opens_and_marks_them(
        self, client: httpx2.AsyncClient
    ) -> None:
        album_id = await _add_album("Swim", "Odessa", in_library=False)

        assert await _titles(client) == []
        body = (await client.get(f"/api/v1/albums/{album_id}")).json()

        assert body["track_count"] == 0
        assert [
            (t["track"]["title"], t["track"]["outside_library"]) for t in body["tracks"]
        ] == [("Odessa", True)]

    async def test_an_unknown_album_404s_in_the_error_envelope(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get(f"/api/v1/albums/{uuid7()}")

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_no_read_reaches_another_users_album(client: httpx2.AsyncClient) -> None:
    theirs = await _add_album("Swim", "Odessa", user_id="a-stranger")

    assert (await client.get(f"/api/v1/albums/{theirs}")).status_code == 404
    listed = (await client.get("/api/v1/albums")).json()
    assert (listed["data"], listed["total"]) == ([], 0)
    # A track of the caller's own shows up here when the filter is ignored.
    await _add_album("Our Love", "Silver")
    tracks = await client.get("/api/v1/tracks", params={"album_id": str(theirs)})
    assert tracks.json()["data"] == []


async def test_tracks_filter_by_album_and_name_it(client: httpx2.AsyncClient) -> None:
    swim = await _add_album("Swim", "Odessa")
    await _add_album("Our Love", "Silver")

    body = (await client.get("/api/v1/tracks", params={"album_id": str(swim)})).json()

    (track,) = body["data"]
    assert (track["title"], track["album_id"]) == ("Odessa", str(swim))
    detail = (await client.get(f"/api/v1/tracks/{track['id']}")).json()
    assert detail["album_id"] == str(swim)


class TestEnrichAlbumsEndpoint:
    """POST /api/v1/albums/enrich."""

    async def test_returns_an_operation_handle(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.post("/api/v1/albums/enrich", json={"limit": 5})

        assert response.status_code == 200
        started = response.json()
        run = (await client.get(f"/api/v1/operation-runs/{started['run_id']}")).json()
        assert run["operation_type"] == "album_enrichment"
        assert run["touched"] == ["operation-runs", "albums"]

    async def test_the_background_run_keeps_its_user(
        self, client: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """As anyone else the policies hide every album, and the run does nothing."""
        album_id = await _add_album("Swim", "Odessa")
        group = ReleaseGroup(
            mbid="rg-swim",
            title="Swim",
            primary_credit="Caribou",
            album_type="album",
            secondary_types=frozenset(),
            first_release_date=None,
        )
        musicbrainz = AsyncMock(
            search_release_groups=AsyncMock(return_value=[group]),
            lookup_release_group=AsyncMock(return_value=group),
        )
        monkeypatch.setattr(
            DatabaseUnitOfWork, "get_album_enrichment_provider", lambda _: musicbrainz
        )
        spotify = AsyncMock(
            get_album_payloads=AsyncMock(return_value=AlbumPayloads(found={}))
        )
        connector_users: list[str] = []

        def _connector(_service: str, _uow: object) -> AsyncMock:
            connector_users.append(get_current_user_id_from_context())
            return spotify

        monkeypatch.setattr(
            enrich_albums_mod, "resolve_album_payload_connector", _connector
        )
        launched = []
        monkeypatch.setattr(
            sse_operations_mod,
            "launch_background",
            lambda _name, factory, **_: launched.append(factory),
        )
        monkeypatch.setattr(SSEConstants, "GRACE_PERIOD_SECONDS", 0)
        started = (await client.post("/api/v1/albums/enrich", json={})).json()

        # A new context, so that the run cannot take its user from the request.
        (factory,) = launched
        await asyncio.create_task(factory(), context=contextvars.Context())

        run = (await client.get(f"/api/v1/operation-runs/{started['run_id']}")).json()
        assert (run["status"], run["counts"]["albums_processed"]) == ("complete", 1)
        album = (await client.get(f"/api/v1/albums/{album_id}")).json()
        assert album["release_group_mbid"] == "rg-swim"
        assert connector_users == [TEST_USER_ID]

    async def test_rejects_a_zero_limit(self, client: httpx2.AsyncClient) -> None:
        response = await client.post("/api/v1/albums/enrich", json={"limit": 0})

        assert response.status_code == 422


async def test_a_playlist_row_names_its_tracks_album(
    client: httpx2.AsyncClient,
) -> None:
    swim = await _add_album("Swim", "Odessa")
    listed = (await client.get("/api/v1/tracks", params={"album_id": str(swim)})).json()
    playlist = (await client.post("/api/v1/playlists", json={"name": "Mix"})).json()
    added = await client.post(
        f"/api/v1/playlists/{playlist['id']}/tracks",
        json={"track_ids": [listed["data"][0]["id"]]},
    )
    assert added.is_success

    rows = await client.get(f"/api/v1/playlists/{playlist['id']}/tracks")

    (entry,) = rows.json()["data"]
    assert (entry["track"]["title"], entry["track"]["album_id"]) == (
        "Odessa",
        str(swim),
    )
