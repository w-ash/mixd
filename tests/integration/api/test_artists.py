"""Integration tests for the artist API endpoints.

Full request -> route -> use case -> DB -> response, on a fresh database per
test. ``POST /artists/mint`` is covered for its launch contract only — the
background task itself is stubbed out by the client fixture.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

import httpx2
import pytest

from src.application.runner import execute_use_case
from src.domain.entities.artist import Artist
from src.domain.entities.operations import TrackPlay
from src.domain.entities.track import ArtistCredit, Track
from src.interface.api.services import background, detail_fetch
from tests.fixtures import TEST_USER_ID, put_in_library


async def _create_artist(name: str = "Radiohead") -> UUID:
    """Insert one canonical artist and return its id."""
    artist = Artist(name=name, user_id=TEST_USER_ID)

    async def _save(uow) -> UUID:
        async with uow:
            saved = await uow.get_artist_repository().save_artists([artist])
            await uow.commit()
            return saved[0].id

    return await execute_use_case(_save, user_id=TEST_USER_ID)


async def _create_track_credited_to(title: str, artist_id: UUID | None) -> UUID:
    """Insert a library track, its single credit resolved to an artist if given."""
    track = Track(
        id=None,
        title=title,
        artists=[ArtistCredit(credited_name="Radiohead")],
        user_id=TEST_USER_ID,
    )

    async def _save(uow) -> UUID:
        async with uow:
            repo = uow.get_track_repository()
            saved = await repo.save_track(track)
            if artist_id is not None:
                await repo.set_credit_artist_ids(
                    [(saved.id, 0, artist_id)], user_id=TEST_USER_ID
                )
            await put_in_library(uow, saved.id)
            await uow.commit()
            return saved.id

    return await execute_use_case(_save, user_id=TEST_USER_ID)


async def _play(track_id: UUID, times: int) -> None:
    """Record ``times`` plays of a track."""
    first = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    async def _save(uow) -> None:
        async with uow:
            repo = uow.get_plays_repository()
            await repo.bulk_insert_plays([
                TrackPlay(
                    track_id=track_id,
                    user_id=TEST_USER_ID,
                    played_at=first + timedelta(hours=n),
                    service="spotify",
                )
                for n in range(times)
            ])
            await repo.recompute_track_play_aggregates([track_id], user_id=TEST_USER_ID)
            await uow.commit()

    await execute_use_case(_save, user_id=TEST_USER_ID)


class TestListArtistsEndpoint:
    """GET /api/v1/artists."""

    async def test_empty_library(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/artists")

        assert response.status_code == 200
        body = response.json()
        assert body["data"] == []
        assert body["total"] == 0
        assert body["limit"] == 50
        assert body["offset"] == 0

    async def test_returns_artists(self, client: httpx2.AsyncClient) -> None:
        await _create_track_credited_to("Creep", await _create_artist("Radiohead"))
        await _create_track_credited_to("Yellow", await _create_artist("Coldplay"))

        body = (await client.get("/api/v1/artists", params={"sort": "name_asc"})).json()

        assert body["total"] == 2
        assert [a["name"] for a in body["data"]] == ["Coldplay", "Radiohead"]
        assert body["data"][0]["is_favorited"] is False
        assert body["data"][0]["track_count"] == 1
        assert body["data"][0]["play_count"] == 0
        assert body["data"][0]["connectors"] == []

    async def test_no_sort_parameter_means_most_plays_first(
        self, client: httpx2.AsyncClient
    ) -> None:
        few = await _create_artist("Coldplay")
        most = await _create_artist("Radiohead")
        await _play(await _create_track_credited_to("Yellow", few), 1)
        await _play(await _create_track_credited_to("Creep", most), 3)

        body = (await client.get("/api/v1/artists")).json()

        assert [(a["name"], a["play_count"]) for a in body["data"]] == [
            ("Radiohead", 3),
            ("Coldplay", 1),
        ]

    async def test_search_filters_by_name(self, client: httpx2.AsyncClient) -> None:
        await _create_track_credited_to("Creep", await _create_artist("Radiohead"))
        await _create_track_credited_to("Yellow", await _create_artist("Coldplay"))

        body = (await client.get("/api/v1/artists", params={"search": "radio"})).json()

        assert [a["name"] for a in body["data"]] == ["Radiohead"]

    async def test_sort_descending(self, client: httpx2.AsyncClient) -> None:
        await _create_track_credited_to("Creep", await _create_artist("Radiohead"))
        await _create_track_credited_to("Yellow", await _create_artist("Coldplay"))

        body = (
            await client.get("/api/v1/artists", params={"sort": "name_desc"})
        ).json()

        assert [a["name"] for a in body["data"]] == ["Radiohead", "Coldplay"]

    async def test_unknown_sort_is_rejected(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/artists", params={"sort": "nonsense"})

        assert response.status_code == 422

    async def test_favorites_only(self, client: httpx2.AsyncClient) -> None:
        favorited = await _create_artist("Radiohead")
        await _create_artist("Coldplay")
        await client.post(f"/api/v1/artists/{favorited}/favorite")

        body = (
            await client.get("/api/v1/artists", params={"favorites_only": True})
        ).json()

        assert [a["name"] for a in body["data"]] == ["Radiohead"]
        assert body["data"][0]["is_favorited"] is True

    async def test_track_count_reflects_credits(
        self, client: httpx2.AsyncClient
    ) -> None:
        artist_id = await _create_artist("Radiohead")
        await _create_track_credited_to("Creep", artist_id)
        await _create_track_credited_to("Idioteque", artist_id)

        body = (await client.get("/api/v1/artists")).json()

        assert body["data"][0]["track_count"] == 2


class TestArtistDetailEndpoint:
    """GET /api/v1/artists/{id}."""

    async def test_returns_detail(self, client: httpx2.AsyncClient) -> None:
        artist_id = await _create_artist("Radiohead")
        await _play(await _create_track_credited_to("Creep", artist_id), 2)

        response = await client.get(f"/api/v1/artists/{artist_id}")

        assert response.status_code == 200
        body = response.json()
        assert body["id"] == str(artist_id)
        assert body["name"] == "Radiohead"
        assert body["track_count"] == 1
        assert body["play_count"] == 2
        assert body["is_favorited"] is False
        assert body["connector_mappings"] == []
        assert body["related"] == []

    async def test_unknown_artist_404s(self, client: httpx2.AsyncClient) -> None:
        response = await client.get(f"/api/v1/artists/{uuid7()}")

        assert response.status_code == 404


class TestArtistFavoriteEndpoints:
    """POST / DELETE /api/v1/artists/{id}/favorite."""

    async def test_favorite_then_repeat_is_idempotent(
        self, client: httpx2.AsyncClient
    ) -> None:
        artist_id = await _create_artist()

        first = await client.post(f"/api/v1/artists/{artist_id}/favorite")
        second = await client.post(f"/api/v1/artists/{artist_id}/favorite")

        assert first.status_code == 200
        assert first.json() == {
            "artist_id": str(artist_id),
            "is_favorited": True,
            "changed": True,
        }
        assert second.status_code == 200
        assert second.json()["changed"] is False

    async def test_unfavorite_is_idempotent(self, client: httpx2.AsyncClient) -> None:
        artist_id = await _create_artist()
        await client.post(f"/api/v1/artists/{artist_id}/favorite")

        first = await client.delete(f"/api/v1/artists/{artist_id}/favorite")
        second = await client.delete(f"/api/v1/artists/{artist_id}/favorite")

        assert first.status_code == 204
        assert second.status_code == 204
        detail = (await client.get(f"/api/v1/artists/{artist_id}")).json()
        assert detail["is_favorited"] is False

    async def test_favorite_unknown_artist_404s(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.post(f"/api/v1/artists/{uuid7()}/favorite")

        assert response.status_code == 404

    async def test_unfavorite_unknown_artist_404s(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.delete(f"/api/v1/artists/{uuid7()}/favorite")

        assert response.status_code == 404

    async def test_favorite_count_reaches_the_dashboard(
        self, client: httpx2.AsyncClient
    ) -> None:
        artist_id = await _create_artist()
        await client.post(f"/api/v1/artists/{artist_id}/favorite")

        body = (await client.get("/api/v1/stats/dashboard")).json()

        assert body["total_favorite_artists"] == 1


@pytest.mark.parametrize("page", ["list", "detail"])
async def test_a_page_looks_up_what_its_artists_lack(
    client: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    artist_id = await _create_artist("Caribou")
    answer = asyncio.Event()
    asked: list[tuple[list[UUID], str]] = []

    async def _look_up(artist_ids: Sequence[UUID], *, user_id: str) -> None:
        asked.append((list(artist_ids), user_id))
        _ = await answer.wait()

    monkeypatch.setattr(detail_fetch, "run_enrich_artists", _look_up)
    monkeypatch.setattr(detail_fetch, "SETTLING_SECONDS", 0.0)
    url = "/api/v1/artists" + (f"/{artist_id}" if page == "detail" else "")
    params = {"favorites_only": "true"} if page == "list" else {}
    _ = await client.post(f"/api/v1/artists/{artist_id}/favorite")

    pending = [
        (await client.get(url, params=params)).json()["details_pending"]
        for _ in range(2)
    ]
    answer.set()
    await asyncio.gather(*background._background_tasks)

    assert pending == [True, True]
    assert asked == [([artist_id], TEST_USER_ID)]
    assert not (await client.get(url, params=params)).json()["details_pending"]


class TestMintArtistsEndpoint:
    """POST /api/v1/artists/mint."""

    async def test_returns_an_operation_handle(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.post("/api/v1/artists/mint", json={})

        assert response.status_code == 200
        assert "operation_id" in response.json()

    async def test_accepts_a_dry_run(self, client: httpx2.AsyncClient) -> None:
        response = await client.post(
            "/api/v1/artists/mint", json={"limit": 10, "dry_run": True}
        )

        assert response.status_code == 200

    async def test_rejects_a_zero_limit(self, client: httpx2.AsyncClient) -> None:
        response = await client.post("/api/v1/artists/mint", json={"limit": 0})

        assert response.status_code == 422


class TestTracksByArtist:
    """GET /api/v1/tracks?artist_id=."""

    async def test_filters_to_the_artists_tracks(
        self, client: httpx2.AsyncClient
    ) -> None:
        artist_id = await _create_artist("Radiohead")
        await _create_track_credited_to("Creep", artist_id)
        await _create_track_credited_to("Unrelated", None)

        body = (
            await client.get("/api/v1/tracks", params={"artist_id": str(artist_id)})
        ).json()

        assert [t["title"] for t in body["data"]] == ["Creep"]
        assert body["data"][0]["artists"][0]["artist_id"] == str(artist_id)

    async def test_unknown_artist_yields_nothing(
        self, client: httpx2.AsyncClient
    ) -> None:
        await _create_track_credited_to("Creep", None)

        body = (
            await client.get("/api/v1/tracks", params={"artist_id": str(uuid7())})
        ).json()

        assert body["data"] == []


class TestTwoArtistsWithOneName:
    """What the artist list and page show of two artists named Mono."""

    async def _two(self) -> tuple[UUID, UUID]:
        """The first has two songs. The second has one, with more plays."""
        first, second = await _create_artist("Mono"), await _create_artist("MONO")
        await _create_track_credited_to("Pure as Snow", first)
        await _create_track_credited_to("Halcyon", first)
        await _play(await _create_track_credited_to("Life in Mono", second), 3)
        return first, second

    async def test_each_says_what_tells_it_from_the_other(
        self, client: httpx2.AsyncClient
    ) -> None:
        first, second = await self._two()
        alone = await _create_artist("Radiohead")
        await _create_track_credited_to("Creep", alone)

        rows = {
            row["id"]: row["same_name"]
            for row in (await client.get("/api/v1/artists")).json()["data"]
        }
        page = (await client.get(f"/api/v1/artists/{first}")).json()

        assert rows == {
            str(first): {"disambiguation": None, "example_title": "Halcyon"},
            str(second): {"disambiguation": None, "example_title": "Life in Mono"},
            str(alone): None,
        }
        assert page["same_name"] == rows[str(first)]
        assert page["includes"] == []
        assert page["others"] == [
            {
                "id": str(second),
                "name": "MONO",
                "disambiguation": None,
                "track_count": 1,
                "play_count": 3,
                "example_title": "Life in Mono",
                "decided_by": None,
            }
        ]
        assert (await client.get(f"/api/v1/artists/{alone}")).json()["others"] == []

    async def test_the_same_shows_them_as_one_and_different_parts_them(
        self, client: httpx2.AsyncClient
    ) -> None:
        first, second = await self._two()
        answer = f"/api/v1/artists/{first}/answers/{second}"

        joined = await client.put(answer, json={"same": True})
        listed = (await client.get("/api/v1/artists")).json()
        page = (await client.get(f"/api/v1/artists/{second}")).json()

        assert joined.status_code == 200
        assert [
            ({row["artist_id"], row["other_id"]}, row["said"])
            for row in joined.json()["replaced"]
        ] == [({str(first), str(second)}, None)]
        assert [(a["id"], a["track_count"]) for a in listed["data"]] == [
            (str(first), 3)
        ]
        assert (page["id"], page["play_count"]) == (str(first), 3)
        assert [(a["id"], a["decided_by"]) for a in page["includes"]] == [
            (str(second), "user")
        ]
        assert (page["others"], page["same_name"]) == ([], None)

        parted = await client.put(answer, json={"same": False})
        page = (await client.get(f"/api/v1/artists/{second}")).json()

        assert [row["said"]["same"] for row in parted.json()["replaced"]] == [True]
        assert page["id"] == str(second)
        assert [(a["id"], a["decided_by"]) for a in page["others"]] == [
            (str(first), "user")
        ]

    async def test_the_filter_shows_a_name_until_somebody_decided(
        self, client: httpx2.AsyncClient
    ) -> None:
        first, second = await self._two()
        await _create_track_credited_to("Creep", await _create_artist("Radiohead"))
        answer = f"/api/v1/artists/{first}/answers/{second}"

        async def _undecided() -> set[str]:
            response = await client.get("/api/v1/artists", params={"same_name": True})
            assert response.json()["total"] == len(response.json()["data"])
            return {row["id"] for row in response.json()["data"]}

        assert await _undecided() == {str(first), str(second)}
        for same in (True, False):
            said = await client.put(answer, json={"same": same})
            assert await _undecided() == set()

            undone = await client.put("/api/v1/artists/answers", json=said.json())
            assert (undone.status_code, undone.content) == (204, b"")
            assert await _undecided() == {str(first), str(second)}

    async def test_an_undo_brings_back_the_answer_before(
        self, client: httpx2.AsyncClient
    ) -> None:
        first, second = await self._two()
        answer = f"/api/v1/artists/{first}/answers/{second}"
        _ = await client.put(answer, json={"same": True})

        parted = await client.put(answer, json={"same": False})
        for _ in range(2):
            _ = await client.put("/api/v1/artists/answers", json=parted.json())

        page = (await client.get(f"/api/v1/artists/{second}")).json()
        assert [(a["id"], a["decided_by"]) for a in page["includes"]] == [
            (str(second), "user")
        ]

    async def test_a_parted_artist_with_another_name_can_be_brought_back(
        self, client: httpx2.AsyncClient
    ) -> None:
        prince, symbol = await _create_artist("Prince"), await _create_artist("Symbol")
        await _create_track_credited_to("Kiss", prince)
        answer = f"/api/v1/artists/{prince}/answers/{symbol}"
        for same in (True, False):
            _ = await client.put(answer, json={"same": same})

        pages = [
            (await client.get(f"/api/v1/artists/{artist}")).json()
            for artist in (prince, symbol)
        ]

        assert [
            [(a["id"], a["decided_by"]) for a in page["others"]] for page in pages
        ] == [[(str(symbol), "user")], [(str(prince), "user")]]
        # They do not share a name, so nothing has to tell them apart.
        assert [page["same_name"] for page in pages] == [None, None]

        _ = await client.put(answer, json={"same": True})
        page = (await client.get(f"/api/v1/artists/{symbol}")).json()
        assert [a["id"] for a in page["includes"]] == [str(symbol)]
        assert page["others"] == []

    async def test_an_artist_that_is_not_there_is_a_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        artist = await _create_artist("Mono")

        for url in (f"{artist}/answers/{uuid7()}", f"{uuid7()}/answers/{artist}"):
            response = await client.put(f"/api/v1/artists/{url}", json={"same": True})
            assert response.status_code == 404
        gone = {"artist_id": str(artist), "other_id": str(uuid7()), "said": None}
        undone = await client.put("/api/v1/artists/answers", json={"replaced": [gone]})
        assert undone.status_code == 404

    async def test_one_artist_twice_is_a_400(self, client: httpx2.AsyncClient) -> None:
        artist = await _create_artist("Mono")

        response = await client.put(
            f"/api/v1/artists/{artist}/answers/{artist}", json={"same": True}
        )

        assert response.status_code == 400

    async def test_the_page_looks_up_the_ones_beside_it_too(
        self, client: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """So the proof arrives while the page is open."""
        first, second = await self._two()
        third = await _create_artist("Mono")
        await _create_track_credited_to("Formica Blues", third)
        _ = await client.put(
            f"/api/v1/artists/{first}/answers/{third}", json={"same": True}
        )
        asked: list[UUID] = []

        async def _look_up(artist_ids: Sequence[UUID], *, user_id: str) -> None:
            asked.extend(artist_ids)

        monkeypatch.setattr(detail_fetch, "run_enrich_artists", _look_up)

        page = (await client.get(f"/api/v1/artists/{first}")).json()
        await asyncio.gather(*background._background_tasks)

        assert page["details_pending"] is True
        assert set(asked) == {first, second, third}
