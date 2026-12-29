"""Integration tests for GET/PATCH /api/v1/settings.

The whole data path here changed when the route moved off a module-level
repository singleton onto ``execute_use_case`` — including where the RLS user
context comes from — so these exercise the real request → use case → repo → DB
cycle rather than mocking the use case.
"""

import httpx2
import pytest

_URL = "/api/v1/settings"


class TestGetSettings:
    async def test_returns_defaults_when_never_set(
        self, client: httpx2.AsyncClient
    ) -> None:
        """A brand-new user must get a usable object, not a 404 or empty body."""
        resp = await client.get(_URL)

        assert resp.status_code == 200
        assert resp.json()["theme_mode"] == "dark"


class TestPatchSettings:
    async def test_patch_persists_and_is_readable(
        self, client: httpx2.AsyncClient
    ) -> None:
        patched = await client.patch(_URL, json={"theme_mode": "light"})

        assert patched.status_code == 200
        assert patched.json()["theme_mode"] == "light"

        # A separate request proves the write committed rather than living in
        # the request's own transaction.
        assert (await client.get(_URL)).json()["theme_mode"] == "light"

    async def test_empty_patch_leaves_settings_intact(
        self, client: httpx2.AsyncClient
    ) -> None:
        """``exclude_none`` means an all-null body is a no-op, not a wipe."""
        await client.patch(_URL, json={"theme_mode": "light"})

        resp = await client.patch(_URL, json={})

        assert resp.status_code == 200
        assert resp.json()["theme_mode"] == "light"

    async def test_rejects_wrong_type(self, client: httpx2.AsyncClient) -> None:
        resp = await client.patch(_URL, json={"theme_mode": 42})

        assert resp.status_code == 422


class TestLikesFrom:
    """From which rating mixd likes a song on each service."""

    async def test_every_service_that_takes_likes_has_a_default(
        self, client: httpx2.AsyncClient
    ) -> None:
        body = (await client.get(_URL)).json()

        assert body["likes_from"] == {
            "apple": "yah",
            "lastfm": "star",
            "spotify": "yah",
        }

    async def test_a_patch_changes_only_the_services_in_it(
        self, client: httpx2.AsyncClient
    ) -> None:
        await client.patch(_URL, json={"likes_from": {"spotify": "star"}})

        patched = await client.patch(_URL, json={"likes_from": {"lastfm": "yah"}})
        await client.patch(_URL, json={"theme_mode": "light"})

        expected = {"apple": "yah", "lastfm": "yah", "spotify": "star"}
        assert patched.json()["likes_from"] == expected
        assert (await client.get(_URL)).json()["likes_from"] == expected

    @pytest.mark.parametrize(
        "likes_from", [{"napster": "yah"}, {"tidal": "yah"}, {"spotify": "hmm"}]
    )
    async def test_what_no_service_can_take_is_a_422(
        self, client: httpx2.AsyncClient, likes_from: dict[str, str]
    ) -> None:
        resp = await client.patch(
            _URL, json={"theme_mode": "light", "likes_from": likes_from}
        )

        assert resp.status_code == 422
        assert (await client.get(_URL)).json()["theme_mode"] == "dark"
