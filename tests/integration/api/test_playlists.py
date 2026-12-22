"""Integration tests for playlist CRUD API endpoints.

Tests the full request → route handler → use case → database → response cycle
using httpx2.AsyncClient with ASGITransport. Each test gets a fresh database
via the db_session fixture.
"""

import httpx2

from tests.fixtures.factories import nonexistent_id


class TestListPlaylists:
    """GET /api/v1/playlists returns paginated playlist summaries."""

    async def test_empty_list(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/playlists")

        assert response.status_code == 200
        body = response.json()
        assert body["data"] == []
        assert body["total"] == 0
        assert body["limit"] == 50
        assert body["offset"] == 0

    async def test_list_after_create(self, client: httpx2.AsyncClient) -> None:
        await client.post("/api/v1/playlists", json={"name": "Test Playlist"})

        response = await client.get("/api/v1/playlists")

        body = response.json()
        assert body["total"] == 1
        assert body["data"][0]["name"] == "Test Playlist"
        assert body["data"][0]["track_count"] == 0

    async def test_pagination_params(self, client: httpx2.AsyncClient) -> None:
        for i in range(3):
            await client.post("/api/v1/playlists", json={"name": f"Playlist {i}"})

        response = await client.get("/api/v1/playlists?limit=2&offset=1")

        body = response.json()
        assert body["total"] == 3
        assert body["limit"] == 2
        assert body["offset"] == 1
        assert len(body["data"]) == 2

    async def test_searches_and_sorts_before_it_pages(
        self, client: httpx2.AsyncClient
    ) -> None:
        for name in ("Jazz B", "Rock", "jazz a", "Jazz C"):
            await client.post("/api/v1/playlists", json={"name": name})

        response = await client.get(
            "/api/v1/playlists?q=JAZZ&sort=name_asc&limit=2&offset=1"
        )

        body = response.json()
        assert body["total"] == 3
        assert [p["name"] for p in body["data"]] == ["Jazz B", "Jazz C"]

    async def test_unknown_sort_is_a_422(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/playlists?sort=owner_asc")

        assert response.status_code == 422


class TestCreatePlaylist:
    """POST /api/v1/playlists creates a new playlist."""

    async def test_create_with_name_only(self, client: httpx2.AsyncClient) -> None:
        response = await client.post("/api/v1/playlists", json={"name": "My Playlist"})

        assert response.status_code == 201
        body = response.json()
        assert body["name"] == "My Playlist"
        assert body["description"] is None
        assert body["track_count"] == 0
        assert body["entries"] == []
        assert "id" in body

    async def test_create_with_description(self, client: httpx2.AsyncClient) -> None:
        response = await client.post(
            "/api/v1/playlists",
            json={"name": "Chill Vibes", "description": "Relaxing tunes"},
        )

        assert response.status_code == 201
        body = response.json()
        assert body["name"] == "Chill Vibes"
        assert body["description"] == "Relaxing tunes"

    async def test_create_empty_name_returns_400(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.post("/api/v1/playlists", json={"name": ""})

        assert response.status_code == 400
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"

    async def test_create_missing_name_returns_422(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.post("/api/v1/playlists", json={})

        assert response.status_code == 422


class TestGetPlaylist:
    """GET /api/v1/playlists/{id} returns playlist detail."""

    async def test_get_existing_playlist(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post("/api/v1/playlists", json={"name": "Fetch Me"})
        playlist_id = create_resp.json()["id"]

        response = await client.get(f"/api/v1/playlists/{playlist_id}")

        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "Fetch Me"
        assert body["id"] == playlist_id
        assert "entries" in body

    async def test_get_nonexistent_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get(f"/api/v1/playlists/{nonexistent_id()}")

        assert response.status_code == 404
        body = response.json()
        assert body["error"]["code"] == "NOT_FOUND"


class TestUpdatePlaylist:
    """PATCH /api/v1/playlists/{id} updates playlist metadata."""

    async def test_update_name(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post("/api/v1/playlists", json={"name": "Original"})
        playlist_id = create_resp.json()["id"]

        response = await client.patch(
            f"/api/v1/playlists/{playlist_id}", json={"name": "Updated"}
        )

        assert response.status_code == 200
        assert response.json()["name"] == "Updated"

    async def test_update_description(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post("/api/v1/playlists", json={"name": "Test"})
        playlist_id = create_resp.json()["id"]

        response = await client.patch(
            f"/api/v1/playlists/{playlist_id}",
            json={"description": "New description"},
        )

        assert response.status_code == 200
        assert response.json()["description"] == "New description"

    async def test_update_nonexistent_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.patch(
            f"/api/v1/playlists/{nonexistent_id()}", json={"name": "Nope"}
        )

        assert response.status_code == 404


class TestDeletePlaylist:
    """DELETE /api/v1/playlists/{id} removes a playlist."""

    async def test_delete_existing(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post("/api/v1/playlists", json={"name": "Delete Me"})
        playlist_id = create_resp.json()["id"]

        response = await client.delete(f"/api/v1/playlists/{playlist_id}")

        assert response.status_code == 204

        # Verify deleted
        get_resp = await client.get(f"/api/v1/playlists/{playlist_id}")
        assert get_resp.status_code == 404

    async def test_delete_nonexistent_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.delete(f"/api/v1/playlists/{nonexistent_id()}")

        assert response.status_code == 404


class TestGetPlaylistTracks:
    """GET /api/v1/playlists/{id}/tracks returns paginated entries."""

    async def test_empty_playlist_tracks(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post("/api/v1/playlists", json={"name": "Empty"})
        playlist_id = create_resp.json()["id"]

        response = await client.get(f"/api/v1/playlists/{playlist_id}/tracks")

        assert response.status_code == 200
        body = response.json()
        assert body["data"] == []
        assert body["total"] == 0

    async def test_nonexistent_playlist_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get(f"/api/v1/playlists/{nonexistent_id()}/tracks")

        assert response.status_code == 404


class TestManualTrackEditingContract:
    """Add / remove / reorder endpoints — HTTP contract (status codes + errors).

    Happy-path identity preservation is covered against the real repository in
    tests/integration/test_manual_playlist_editing.py; here we pin the route
    wiring: request-schema validation (422), not-found mapping (404), and the
    204 no-content shape for deletes.
    """

    async def _make_playlist(self, client: httpx2.AsyncClient) -> str:
        resp = await client.post("/api/v1/playlists", json={"name": "Editable"})
        return resp.json()["id"]

    async def test_add_empty_track_ids_returns_400(
        self, client: httpx2.AsyncClient
    ) -> None:
        # Empty list parses as JSON; the Command's min_len validator rejects it
        # as a domain ValueError → 400 VALIDATION_ERROR.
        playlist_id = await self._make_playlist(client)

        response = await client.post(
            f"/api/v1/playlists/{playlist_id}/tracks", json={"track_ids": []}
        )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    async def test_add_unknown_track_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        playlist_id = await self._make_playlist(client)

        response = await client.post(
            f"/api/v1/playlists/{playlist_id}/tracks",
            json={"track_ids": [str(nonexistent_id())]},
        )

        assert response.status_code == 404

    async def test_remove_unknown_entry_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        playlist_id = await self._make_playlist(client)

        response = await client.delete(
            f"/api/v1/playlists/{playlist_id}/tracks/{nonexistent_id()}"
        )

        assert response.status_code == 404

    async def test_batch_remove_empty_returns_400(
        self, client: httpx2.AsyncClient
    ) -> None:
        playlist_id = await self._make_playlist(client)

        response = await client.request(
            "DELETE",
            f"/api/v1/playlists/{playlist_id}/tracks",
            json={"entry_ids": []},
        )

        assert response.status_code == 400

    async def test_reorder_mismatched_ids_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        # Empty playlist has 0 entries, so a stray id is not a valid permutation.
        playlist_id = await self._make_playlist(client)

        response = await client.patch(
            f"/api/v1/playlists/{playlist_id}/tracks/reorder",
            json={"entry_ids": [str(nonexistent_id())]},
        )

        assert response.status_code == 404
