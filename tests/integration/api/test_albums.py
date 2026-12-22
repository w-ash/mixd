"""Integration tests for the album API endpoints.

``POST /albums/enrich`` is covered for its launch contract only: the client
fixture stubs out the background task.
"""

import httpx2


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

    async def test_rejects_a_zero_limit(self, client: httpx2.AsyncClient) -> None:
        response = await client.post("/api/v1/albums/enrich", json={"limit": 0})

        assert response.status_code == 422
