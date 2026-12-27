"""Integration tests for workflow API endpoints.

Tests the full request -> route -> use case -> database -> response cycle.
"""

import httpx2
import pytest

import src.interface.api.routes.workflows as _workflows_mod
from tests.fixtures.factories import nonexistent_id
from tests.integration.api.conftest import (
    valid_workflow_definition as _valid_definition,
)


class TestListWorkflows:
    async def test_empty_list(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/workflows")

        assert response.status_code == 200
        body = response.json()
        # A fresh user starts with no workflows — templates are not user rows.
        assert body["data"] == []
        assert body["total"] == 0

    async def test_list_after_create(self, client: httpx2.AsyncClient) -> None:
        await client.post("/api/v1/workflows", json={"definition": _valid_definition()})

        response = await client.get("/api/v1/workflows")
        body = response.json()
        assert body["total"] == 1
        assert [w["name"] for w in body["data"]] == ["Test Workflow"]


class TestCreateWorkflow:
    async def test_create_valid(self, client: httpx2.AsyncClient) -> None:
        response = await client.post(
            "/api/v1/workflows", json={"definition": _valid_definition()}
        )

        assert response.status_code == 201
        body = response.json()
        assert body["name"] == "Test Workflow"
        assert body["task_count"] == 1
        assert "definition" in body
        assert "id" in body

    async def test_create_invalid_empty_tasks(self, client: httpx2.AsyncClient) -> None:
        definition = _valid_definition()
        definition["tasks"] = []

        response = await client.post(
            "/api/v1/workflows", json={"definition": definition}
        )

        assert response.status_code == 400

    async def test_create_missing_definition(self, client: httpx2.AsyncClient) -> None:
        response = await client.post("/api/v1/workflows", json={})

        assert response.status_code == 422


class TestWorkflowTemplates:
    async def test_list_templates(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/workflows/templates")

        assert response.status_code == 200
        # Built-in definitions are bundled with the app; Hidden Gems is one.
        by_id = {t["id"]: t for t in response.json()}
        hidden_gems = by_id["hidden_gems"]
        assert hidden_gems["name"] == "Hidden Gems Discovery"
        assert hidden_gems["task_count"] == 6
        # node_types are the distinct node categories in the pipeline.
        assert set(hidden_gems["node_types"]) == {
            "source",
            "enricher",
            "filter",
            "sorter",
            "selector",
            "destination",
        }

    async def test_use_template_creates_editable_user_workflow(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.post(
            "/api/v1/workflows/templates/hidden_gems/use", json={"connector": "spotify"}
        )

        assert response.status_code == 201
        body = response.json()
        assert body["name"] == "Hidden Gems Discovery"
        assert body["task_count"] == 6
        created = body["definition"]["tasks"][-1]
        assert created["type"] == "destination.create_playlist"
        assert created["config"]["connector"] == "spotify"
        wf_id = body["id"]

        # The instantiated workflow is a real, editable user workflow (not read-only).
        update = await client.patch(
            f"/api/v1/workflows/{wf_id}", json={"definition": body["definition"]}
        )
        assert update.status_code == 200

    async def test_use_unknown_template_404(self, client: httpx2.AsyncClient) -> None:
        response = await client.post(
            "/api/v1/workflows/templates/does-not-exist/use", json={}
        )

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"


class TestDuplicateWorkflow:
    async def test_duplicate_creates_independent_copy(
        self, client: httpx2.AsyncClient
    ) -> None:
        create = await client.post(
            "/api/v1/workflows", json={"definition": _valid_definition()}
        )
        original = create.json()

        response = await client.post(f"/api/v1/workflows/{original['id']}/duplicate")

        assert response.status_code == 201
        copy = response.json()
        assert copy["id"] != original["id"]
        assert copy["name"].endswith("(copy)")
        assert copy["task_count"] == original["task_count"]

    async def test_duplicates_get_distinct_slugs(
        self, client: httpx2.AsyncClient
    ) -> None:
        """Each duplicate mints a fresh definition slug (no CLI/seeder collisions)."""
        original = (
            await client.post(
                "/api/v1/workflows", json={"definition": _valid_definition()}
            )
        ).json()

        first = (
            await client.post(f"/api/v1/workflows/{original['id']}/duplicate")
        ).json()
        second = (
            await client.post(f"/api/v1/workflows/{original['id']}/duplicate")
        ).json()

        slugs = {
            original["definition"]["id"],
            first["definition"]["id"],
            second["definition"]["id"],
        }
        assert len(slugs) == 3  # source + both copies are all distinct

    async def test_duplicate_nonexistent_404(self, client: httpx2.AsyncClient) -> None:
        response = await client.post(f"/api/v1/workflows/{nonexistent_id()}/duplicate")

        assert response.status_code == 404


class TestGetWorkflow:
    async def test_get_existing(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post(
            "/api/v1/workflows", json={"definition": _valid_definition()}
        )
        wf_id = create_resp.json()["id"]

        response = await client.get(f"/api/v1/workflows/{wf_id}")

        assert response.status_code == 200
        body = response.json()
        assert body["id"] == wf_id
        assert "definition" in body

    async def test_get_nonexistent(self, client: httpx2.AsyncClient) -> None:
        response = await client.get(f"/api/v1/workflows/{nonexistent_id()}")

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"

    async def test_detail_includes_last_run(
        self, client: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """GET /workflows/{id} should include last_run when runs exist."""
        monkeypatch.setattr(_workflows_mod, "launch_background", lambda *a, **kw: None)

        create_resp = await client.post(
            "/api/v1/workflows", json={"definition": _valid_definition()}
        )
        wf_id = create_resp.json()["id"]

        # Trigger a run (background execution is stubbed)
        run_resp = await client.post(f"/api/v1/workflows/{wf_id}/run")
        assert run_resp.status_code == 202
        run_id = run_resp.json()["run_id"]

        # GET detail should include last_run
        detail_resp = await client.get(f"/api/v1/workflows/{wf_id}")
        assert detail_resp.status_code == 200
        body = detail_resp.json()
        assert body["last_run"] is not None
        assert body["last_run"]["id"] == run_id
        assert body["last_run"]["status"] == "pending"


class TestUpdateWorkflow:
    async def test_update_user_workflow(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post(
            "/api/v1/workflows", json={"definition": _valid_definition()}
        )
        wf_id = create_resp.json()["id"]

        updated_def = _valid_definition()
        updated_def["name"] = "Updated Name"

        response = await client.patch(
            f"/api/v1/workflows/{wf_id}", json={"definition": updated_def}
        )

        assert response.status_code == 200
        assert response.json()["name"] == "Updated Name"

    async def test_update_nonexistent(self, client: httpx2.AsyncClient) -> None:
        response = await client.patch(
            f"/api/v1/workflows/{nonexistent_id()}",
            json={"definition": _valid_definition()},
        )

        assert response.status_code == 404


class TestValidateWorkflow:
    async def test_valid_workflow(self, client: httpx2.AsyncClient) -> None:
        response = await client.post(
            "/api/v1/workflows/validate",
            json={"definition": _valid_definition()},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["valid"] is True
        assert body["errors"] == []

    async def test_invalid_empty_tasks(self, client: httpx2.AsyncClient) -> None:
        definition = _valid_definition()
        definition["tasks"] = []

        response = await client.post(
            "/api/v1/workflows/validate",
            json={"definition": definition},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["valid"] is False
        assert len(body["errors"]) >= 1


class TestDefinitionVersion:
    """definition_version exposed in workflow and run API responses."""

    async def test_new_workflow_has_version_1(self, client: httpx2.AsyncClient) -> None:
        resp = await client.post(
            "/api/v1/workflows", json={"definition": _valid_definition()}
        )

        assert resp.status_code == 201
        assert resp.json()["definition_version"] == 1

    async def test_version_in_get_detail(self, client: httpx2.AsyncClient) -> None:
        create_resp = await client.post(
            "/api/v1/workflows", json={"definition": _valid_definition()}
        )
        wf_id = create_resp.json()["id"]

        resp = await client.get(f"/api/v1/workflows/{wf_id}")
        assert resp.json()["definition_version"] == 1

    async def test_version_in_list(self, client: httpx2.AsyncClient) -> None:
        await client.post("/api/v1/workflows", json={"definition": _valid_definition()})

        resp = await client.get("/api/v1/workflows")
        workflows = resp.json()["data"]
        assert [w["definition_version"] for w in workflows] == [1]


class TestListNodeTypes:
    async def test_returns_node_list(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/workflows/nodes")

        assert response.status_code == 200
        body = response.json()
        assert isinstance(body, list)
        assert len(body) > 0

        # Verify structure of first node
        node = body[0]
        assert "type" in node
        assert "category" in node
        assert "description" in node

    async def test_exposes_node_io_types(self, client: httpx2.AsyncClient) -> None:
        """The editor draws handles off these, so a source must declare no input."""
        response = await client.get("/api/v1/workflows/nodes")

        by_type = {n["type"]: n for n in response.json()}
        source = by_type["source.playlist"]
        assert source["category"] == "source"
        assert source["input_type"] is None
        assert source["output_type"] == "tracklist"

        destination = by_type["destination.create_playlist"]
        assert destination["category"] == "destination"
        assert destination["input_type"] == "tracklist"
        assert destination["output_type"] == "playlist_id"

    async def test_returns_config_fields(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/workflows/nodes")

        body = response.json()
        # Find source.playlist — it has required config fields
        playlist_node = next(n for n in body if n["type"] == "source.playlist")
        assert "config_fields" in playlist_node
        fields = playlist_node["config_fields"]
        assert len(fields) > 0

        # Verify field structure
        pid_field = next(f for f in fields if f["key"] == "playlist_id")
        assert pid_field["label"] == "Source Playlist"
        assert pid_field["field_type"] == "string"
        assert pid_field["required"] is True
        assert pid_field["description"] is not None

        # Verify required_config derived from config_fields
        assert "playlist_id" in playlist_node["required_config"]

    async def test_config_fields_with_options(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/workflows/nodes")

        body = response.json()
        # Find filter.by_metric — it has select fields with options
        metric_node = next(n for n in body if n["type"] == "filter.by_metric")
        fields = metric_node["config_fields"]

        metric_field = next(f for f in fields if f["key"] == "metric_name")
        assert metric_field["field_type"] == "select"
        # Options come from the enrichers' metrics, play history's among them.
        assert "total_plays" in {opt["value"] for opt in metric_field["options"]}

    async def test_task_ref_and_multi_select_field_types(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get("/api/v1/workflows/nodes")

        body = response.json()
        by_type = {n["type"]: n for n in body}
        exclusion = next(
            f
            for f in by_type["filter.by_tracks"]["config_fields"]
            if f["key"] == "exclusion_source"
        )
        assert exclusion["field_type"] == "task_ref"
        metrics = next(
            f
            for f in by_type["enricher.play_history"]["config_fields"]
            if f["key"] == "metrics"
        )
        assert metrics["field_type"] == "multi_select"
        assert metrics["default"] == ["total_plays", "last_played_dates"]
        assert "primary_input" not in {
            f["key"] for f in by_type["source.playlist"]["config_fields"]
        }
