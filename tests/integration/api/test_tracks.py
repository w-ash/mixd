"""Integration tests for track library API endpoints.

Tests the full request → route → use case → DB → response cycle.
Each test gets a fresh database via the client fixture.
"""

from uuid import UUID, uuid7

import httpx2

from src.infrastructure.persistence.database.models import DBTrackLike
from src.infrastructure.persistence.database.system_engine import get_system_session
from tests.fixtures import TEST_USER_ID


async def _create_track(
    client: httpx2.AsyncClient,
    title: str,
    artist: str = "Artist",
    user_id: str = TEST_USER_ID,
) -> UUID:
    """Create a track via playlist creation (tracks need to exist in DB).

    Since there's no direct track creation API, we insert tracks via
    the database. Use the internal test helper instead.
    """
    # Tracks are created via imports/playlist sync in production.
    # For API tests, we create them via the DB directly using the
    # application's own infrastructure.
    from src.application.runner import execute_use_case
    from src.domain.entities.track import ArtistCredit, Track

    track = Track(
        id=None,
        title=title,
        artists=[ArtistCredit(credited_name=artist)],
        user_id=user_id,
    )
    return await execute_use_case(lambda uow: _save_track(uow, track), user_id=user_id)


async def _save_track(uow, track) -> UUID:
    """Save a track via UoW and return its ID."""
    async with uow:
        repo = uow.get_track_repository()
        saved = await repo.save_track(track)
        await uow.commit()
        return saved.id


async def _create_library_track(
    client: httpx2.AsyncClient, title: str, artist: str = "Artist"
) -> UUID:
    """Create a track, and a playlist that holds it."""
    track_id = await _create_track(client, title, artist)
    playlist = (await client.post("/api/v1/playlists", json={"name": "Mix"})).json()
    added = await client.post(
        f"/api/v1/playlists/{playlist['id']}/tracks",
        json={"track_ids": [str(track_id)]},
    )
    assert added.is_success
    return track_id


class TestListTracksEndpoint:
    """GET /api/v1/tracks returns paginated track listing."""

    async def test_empty_library(self, client: httpx2.AsyncClient) -> None:
        response = await client.get("/api/v1/tracks")

        assert response.status_code == 200
        body = response.json()
        assert body["data"] == []
        assert body["total"] == 0
        assert body["limit"] == 50
        assert body["offset"] == 0

    async def test_returns_tracks(self, client: httpx2.AsyncClient) -> None:
        await _create_library_track(client, "Creep", "Radiohead")
        await _create_library_track(client, "Yellow", "Coldplay")

        response = await client.get("/api/v1/tracks")

        body = response.json()
        assert body["total"] == 2
        assert len(body["data"]) == 2

    async def test_pagination(self, client: httpx2.AsyncClient) -> None:
        for i in range(5):
            await _create_library_track(client, f"Track {i}")

        response = await client.get("/api/v1/tracks?limit=2&offset=2")

        body = response.json()
        assert body["total"] == 5
        assert body["limit"] == 2
        assert body["offset"] == 2
        assert len(body["data"]) == 2

    async def test_search_by_title(self, client: httpx2.AsyncClient) -> None:
        await _create_library_track(client, "Creep", "Radiohead")
        await _create_library_track(client, "Yellow", "Coldplay")

        response = await client.get("/api/v1/tracks?q=Creep")

        body = response.json()
        assert body["total"] == 1
        assert body["data"][0]["title"] == "Creep"

    async def test_search_by_artist(self, client: httpx2.AsyncClient) -> None:
        await _create_library_track(client, "Creep", "Radiohead")
        await _create_library_track(client, "Yellow", "Coldplay")

        response = await client.get("/api/v1/tracks?q=Radiohead")

        body = response.json()
        assert body["total"] == 1

    async def test_search_min_length_validation(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get("/api/v1/tracks?q=a")

        assert response.status_code == 422

    async def test_sort_parameter(self, client: httpx2.AsyncClient) -> None:
        await _create_library_track(client, "Zebra")
        await _create_library_track(client, "Alpha")

        response = await client.get("/api/v1/tracks?sort=title_asc")

        body = response.json()
        titles = [t["title"] for t in body["data"]]
        assert titles == ["Alpha", "Zebra"]

    async def test_list_row_for_a_fresh_track(self, client: httpx2.AsyncClient) -> None:
        """A track with no mappings, likes, tags or plays lists with empty summaries."""
        track_id = await _create_library_track(client, "Test Song", "Test Artist")

        response = await client.get("/api/v1/tracks")

        track = response.json()["data"][0]
        assert track["id"] == str(track_id)
        assert track["title"] == "Test Song"
        assert [a["name"] for a in track["artists"]] == ["Test Artist"]
        assert track["album"] is None
        assert track["duration_ms"] is None
        assert track["connector_names"] == []
        assert track["is_liked"] is False
        assert track["tags"] == []
        assert track["total_plays"] == 0


class TestLibraryRule:
    """GET /api/v1/tracks?library=, and what brings a track in."""

    async def test_a_playlist_brings_an_only_skipped_track_into_the_library(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id = await _create_track(client, "Creep")

        async def listed(library: str) -> list[tuple[str, bool]]:
            params = {"library": library}
            body = (await client.get("/api/v1/tracks", params=params)).json()
            return [(t["title"], t["only_skipped"]) for t in body["data"]]

        assert await listed("in") == []
        assert await listed("skipped") == await listed("all") == [("Creep", True)]
        detail = (await client.get(f"/api/v1/tracks/{track_id}")).json()
        assert (detail["title"], detail["only_skipped"]) == ("Creep", True)

        mix = (await client.post("/api/v1/playlists", json={"name": "Mix"})).json()
        added = await client.post(
            f"/api/v1/playlists/{mix['id']}/tracks",
            json={"track_ids": [str(track_id)]},
        )

        assert added.is_success
        assert await listed("in") == await listed("all") == [("Creep", False)]
        assert await listed("skipped") == []
        detail = (await client.get(f"/api/v1/tracks/{track_id}")).json()
        assert detail["only_skipped"] is False

    async def test_an_unknown_scope_is_rejected(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get("/api/v1/tracks", params={"library": "out"})

        assert response.status_code == 422


class TestGetTrackDetailEndpoint:
    """GET /api/v1/tracks/{id} returns full track details."""

    async def test_get_existing_track(self, client: httpx2.AsyncClient) -> None:
        track_id = await _create_track(client, "Creep", "Radiohead")

        response = await client.get(f"/api/v1/tracks/{track_id}")

        assert response.status_code == 200
        body = response.json()
        assert body["title"] == "Creep"
        assert body["artists"][0]["name"] == "Radiohead"

    async def test_detail_for_a_fresh_track(self, client: httpx2.AsyncClient) -> None:
        """A track with no mappings, likes, playlists or plays has empty sections."""
        track_id = await _create_track(client, "Test Song")

        response = await client.get(f"/api/v1/tracks/{track_id}")

        body = response.json()
        assert body["connector_mappings"] == []
        assert body["like_status"] == {}
        assert body["playlists"] == []
        assert body["play_summary"] == {
            "total_plays": 0,
            "first_played": None,
            "last_played": None,
        }

    async def test_nonexistent_track_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get(f"/api/v1/tracks/{uuid7()}")

        assert response.status_code == 404


class TestMergeTrackEndpoint:
    """POST /api/v1/tracks/{id}/merge merges a duplicate into the winner."""

    async def test_merge_returns_winner(self, client: httpx2.AsyncClient) -> None:
        winner_id = await _create_track(client, "Creep", "Radiohead")
        loser_id = await _create_track(client, "Creep (Remaster)", "Radiohead")

        response = await client.post(
            f"/api/v1/tracks/{winner_id}/merge",
            json={"loser_id": str(loser_id)},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["id"] == str(winner_id)
        assert body["title"] == "Creep"

    async def test_loser_is_deleted_after_merge(
        self, client: httpx2.AsyncClient
    ) -> None:
        winner_id = await _create_track(client, "Winner")
        loser_id = await _create_track(client, "Loser")

        await client.post(
            f"/api/v1/tracks/{winner_id}/merge",
            json={"loser_id": str(loser_id)},
        )

        response = await client.get(f"/api/v1/tracks/{loser_id}")
        assert response.status_code == 404

    async def test_a_track_another_user_references_returns_409(
        self, client: httpx2.AsyncClient
    ) -> None:
        winner_id = await _create_track(client, "Winner")
        loser_id = await _create_track(client, "Loser")
        async with get_system_session() as session:
            session.add(
                DBTrackLike(track_id=loser_id, service="spotify", user_id="other")
            )

        response = await client.post(
            f"/api/v1/tracks/{winner_id}/merge", json={"loser_id": str(loser_id)}
        )

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "TRACK_STILL_REFERENCED"
        assert (await client.get(f"/api/v1/tracks/{loser_id}")).status_code == 200

    async def test_merge_returns_the_losers_tags(
        self, client: httpx2.AsyncClient
    ) -> None:
        winner_id = await _create_track(client, "Winner")
        loser_id = await _create_track(client, "Loser")
        await client.post(f"/api/v1/tracks/{loser_id}/tags", json={"tag": "gym"})

        response = await client.post(
            f"/api/v1/tracks/{winner_id}/merge", json={"loser_id": str(loser_id)}
        )

        assert response.json()["tags"] == ["gym"]

    async def test_self_merge_returns_400(self, client: httpx2.AsyncClient) -> None:
        track_id = await _create_track(client, "Solo")

        response = await client.post(
            f"/api/v1/tracks/{track_id}/merge",
            json={"loser_id": str(track_id)},
        )

        assert response.status_code == 400

    async def test_nonexistent_loser_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        winner_id = await _create_track(client, "Winner")

        response = await client.post(
            f"/api/v1/tracks/{winner_id}/merge",
            json={"loser_id": str(uuid7())},
        )

        assert response.status_code == 404


class TestListTracksFacets:
    """GET /api/v1/tracks?include_facets=true returns per-facet counts."""

    async def test_facets_default_absent(self, client: httpx2.AsyncClient) -> None:
        """Without include_facets, facets field is absent/null."""
        await _create_track(client, "Song")
        response = await client.get("/api/v1/tracks")
        body = response.json()
        assert body.get("facets") is None

    async def test_facets_empty_library(self, client: httpx2.AsyncClient) -> None:
        """Empty library returns zero-valued facets without errors."""
        response = await client.get("/api/v1/tracks?include_facets=true")
        assert response.status_code == 200
        facets = response.json()["facets"]
        assert facets is not None
        # preference is empty dict when there are no tracks
        assert facets["preference"] == {}
        assert facets["liked"] == {"true": 0, "false": 0}
        assert facets["connector"] == {}

    async def test_unrated_count_populated_when_tracks_have_no_preference(
        self, client: httpx2.AsyncClient
    ) -> None:
        """Tracks without a preference row contribute to the 'unrated' bucket."""
        await _create_library_track(client, "A")
        await _create_library_track(client, "B")

        response = await client.get("/api/v1/tracks?include_facets=true")

        body = response.json()
        assert body["total"] == 2
        assert body["facets"]["preference"] == {"unrated": 2}


class TestListTracksPlayFilters:
    async def test_min_plays_narrows_the_listing(
        self, client: httpx2.AsyncClient
    ) -> None:
        await _create_library_track(client, "A")

        response = await client.get("/api/v1/tracks?min_plays=1")

        assert response.status_code == 200
        # No plays imported, so a play-count floor excludes everything.
        assert response.json()["total"] == 0

    async def test_never_played_with_min_plays_is_a_400_not_an_empty_page(
        self, client: httpx2.AsyncClient
    ) -> None:
        """The pair means ``play_count >= 10 AND play_count = 0``. Answering
        with an empty library reads as a fact about the user's data rather
        than a contradiction in the request."""
        await _create_track(client, "A")

        response = await client.get("/api/v1/tracks?min_plays=10&never_played=true")

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    async def test_contradictory_recency_bounds_are_a_400(
        self, client: httpx2.AsyncClient
    ) -> None:
        response = await client.get(
            "/api/v1/tracks?played_within=7&not_played_within=730"
        )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def _preference(client: httpx2.AsyncClient, track_id: UUID) -> str | None:
    """The stored preference, as the track detail reports it."""
    detail = await client.get(f"/api/v1/tracks/{track_id}")
    return detail.json()["preference"]


class TestTrackPreference:
    """PUT and DELETE /api/v1/tracks/{id}/preference."""

    async def test_put_lowers_a_star_and_reports_the_stored_state(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id = await _create_track(client, "Creep")
        await client.put(
            f"/api/v1/tracks/{track_id}/preference", json={"state": "star"}
        )

        response = await client.put(
            f"/api/v1/tracks/{track_id}/preference", json={"state": "yah"}
        )

        assert response.status_code == 200
        assert response.json() == {
            "track_id": str(track_id),
            "state": "yah",
            "changed": True,
        }
        assert await _preference(client, track_id) == "yah"

    async def test_delete_clears_and_repeats_safely(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id = await _create_track(client, "Creep")
        await client.put(
            f"/api/v1/tracks/{track_id}/preference", json={"state": "star"}
        )

        first = await client.delete(f"/api/v1/tracks/{track_id}/preference")
        second = await client.delete(f"/api/v1/tracks/{track_id}/preference")

        assert (first.status_code, second.status_code) == (204, 204)
        assert await _preference(client, track_id) is None


class TestBatchPreferences:
    """POST /api/v1/tracks/preferences/batch."""

    async def test_mixed_batch_is_stored_and_reported(
        self, client: httpx2.AsyncClient
    ) -> None:
        lowered = await _create_track(client, "Lowered")
        cleared = await _create_track(client, "Cleared")
        same = await _create_track(client, "Same")
        for track_id in (lowered, cleared, same):
            await client.put(
                f"/api/v1/tracks/{track_id}/preference", json={"state": "star"}
            )

        response = await client.post(
            "/api/v1/tracks/preferences/batch",
            json={
                "changes": [
                    {"track_id": str(lowered), "state": "nah"},
                    {"track_id": str(cleared), "state": None},
                    {"track_id": str(same), "state": "star"},
                ]
            },
        )

        assert response.status_code == 200
        assert response.json() == {
            "changed": 2,
            "tracks": [
                {"track_id": str(lowered), "state": "nah", "changed": True},
                {"track_id": str(cleared), "state": None, "changed": True},
                {"track_id": str(same), "state": "star", "changed": False},
            ],
        }
        assert await _preference(client, lowered) == "nah"
        assert await _preference(client, cleared) is None
        assert await _preference(client, same) == "star"

    async def test_another_users_track_is_a_404_and_changes_nothing(
        self, client: httpx2.AsyncClient
    ) -> None:
        mine = await _create_track(client, "Mine")
        theirs = await _create_track(client, "Theirs", user_id="alice")

        response = await client.post(
            "/api/v1/tracks/preferences/batch",
            json={
                "changes": [
                    {"track_id": str(mine), "state": "star"},
                    {"track_id": str(theirs), "state": "star"},
                ]
            },
        )

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"
        assert await _preference(client, mine) is None

    async def test_a_change_without_a_state_is_a_422(
        self, client: httpx2.AsyncClient
    ) -> None:
        """An omitted state must not be read as a request to clear."""
        response = await client.post(
            "/api/v1/tracks/preferences/batch",
            json={"changes": [{"track_id": str(uuid7())}]},
        )

        assert response.status_code == 422

    async def test_more_than_15000_changes_is_a_422(
        self, client: httpx2.AsyncClient
    ) -> None:
        change = {"track_id": str(uuid7()), "state": "yah"}

        response = await client.post(
            "/api/v1/tracks/preferences/batch", json={"changes": [change] * 15_001}
        )

        assert response.status_code == 422
