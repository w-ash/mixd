"""Integration tests for track mapping API endpoints (relink, unlink, set primary).

Tests the full request → route → use case → DB → response cycle.
Each test gets a fresh database via the client fixture.
"""

from uuid import UUID

import httpx2
import pytest

from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from tests.fixtures import TEST_USER_ID
from tests.fixtures.factories import nonexistent_id


async def _create_track_with_mapping(
    client: httpx2.AsyncClient,
    title: str = "Test Track",
    artist: str = "Artist",
    connector: str = "spotify",
    external_id: str = "spotify:test123",
    confidence: int = 100,
) -> tuple[UUID, UUID]:
    """Create a track with a connector mapping. Returns (track_id, mapping_id)."""
    from src.application.runner import execute_use_case
    from src.domain.entities.track import ArtistCredit, Track

    async def _create(uow):
        async with uow:
            track_repo = uow.get_track_repository()
            connector_repo = uow.get_connector_repository()

            track = Track(
                id=None,
                title=title,
                artists=[ArtistCredit(credited_name=artist)],
                user_id=TEST_USER_ID,
            )
            saved = await track_repo.save_track(track)

            await connector_repo.map_track_to_connector(
                saved,
                connector,
                external_id,
                match_method="direct",
                confidence=confidence,
                auto_set_primary=True,
            )
            await uow.commit()

            mappings = await connector_repo.get_full_mappings_for_track(
                saved.id, user_id=TEST_USER_ID
            )
            return saved.id, mappings[0]["mapping_id"]

    return await execute_use_case(_create, user_id=TEST_USER_ID)


async def _add_stale_id_mapping(track_id: UUID, external_id: str) -> UUID:
    """Add a stale-id cache row beside the track's live mapping; returns its id."""
    return await _add_spotify_mapping(
        track_id, external_id, match_method="direct_import_stale_id"
    )


async def _add_spotify_mapping(
    track_id: UUID, external_id: str, *, match_method: str
) -> UUID:
    """Add a non-primary Spotify mapping beside the track's live one; returns its id."""
    from src.application.runner import execute_use_case

    async def _add(uow):
        async with uow:
            track = await uow.get_track_repository().get_track_by_id(
                track_id, user_id=TEST_USER_ID
            )
            connector_repo = uow.get_connector_repository()
            await connector_repo.map_track_to_connector(
                track,
                "spotify",
                external_id,
                match_method=match_method,
                confidence=100,
                auto_set_primary=False,
            )
            await uow.commit()
            mappings = await connector_repo.get_full_mappings_for_track(
                track_id, user_id=TEST_USER_ID
            )
            return next(
                m["mapping_id"]
                for m in mappings
                if m["connector_track_id"] == external_id
            )

    return await execute_use_case(_add, user_id=TEST_USER_ID)


async def _queue_reviews(mapping_id: UUID, *track_ids: UUID) -> None:
    """Ask if the record of a mapping is one of these tracks."""
    from src.application.runner import execute_use_case
    from src.domain.entities.match_review import MatchReview

    async def _queue(uow):
        async with uow:
            mapping = await uow.get_connector_repository().get_mapping_by_id(
                mapping_id, user_id=TEST_USER_ID
            )
            await uow.get_match_review_repository().create_reviews_batch([
                MatchReview(
                    track_id=track_id,
                    connector_name=mapping.connector_name,
                    connector_track_id=mapping.connector_track_id,
                    match_method="search_fallback",
                    confidence=60,
                    match_weight=0.0,
                    user_id=TEST_USER_ID,
                )
                for track_id in track_ids
            ])
            await uow.commit()

    await execute_use_case(_queue, user_id=TEST_USER_ID)


async def _create_bare_track(
    client: httpx2.AsyncClient, title: str, artist: str = "Artist"
) -> UUID:
    """Create a track with no connector mappings."""
    from src.application.runner import execute_use_case
    from src.domain.entities.track import ArtistCredit, Track

    async def _create(uow):
        async with uow:
            track_repo = uow.get_track_repository()
            track = Track(
                id=None,
                title=title,
                artists=[ArtistCredit(credited_name=artist)],
                user_id=TEST_USER_ID,
            )
            saved = await track_repo.save_track(track)
            await uow.commit()
            return saved.id

    return await execute_use_case(_create, user_id=TEST_USER_ID)


class TestRelinkMappingEndpoint:
    """PATCH /api/v1/tracks/{track_id}/mappings/{mapping_id} relinks a mapping."""

    async def test_relink_moves_the_mapping_to_the_target(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)
        target_id = await _create_bare_track(client, "Target Track")

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{mapping_id}",
            json={"new_track_id": str(target_id)},
        )

        assert response.status_code == 200
        body = response.json()
        # The response is the source track, now without the moved mapping.
        assert body["id"] == str(track_id)
        assert body["connector_mappings"] == []
        target = (await client.get(f"/api/v1/tracks/{target_id}")).json()
        assert [m["connector_track_id"] for m in target["connector_mappings"]] == [
            "spotify:test123"
        ]

    async def test_self_relink_returns_400(self, client: httpx2.AsyncClient) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{mapping_id}",
            json={"new_track_id": str(track_id)},
        )

        assert response.status_code == 400

    async def test_nonexistent_target_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{mapping_id}",
            json={"new_track_id": nonexistent_id()},
        )

        assert response.status_code == 404

    async def test_nonexistent_mapping_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, _ = await _create_track_with_mapping(client)

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{nonexistent_id()}",
            json={"new_track_id": nonexistent_id()},
        )

        assert response.status_code == 404

    async def test_track_id_mismatch_returns_400(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)
        other_id = await _create_bare_track(client, "Other")

        response = await client.patch(
            f"/api/v1/tracks/{other_id}/mappings/{mapping_id}",
            json={"new_track_id": nonexistent_id()},
        )

        assert response.status_code == 400


class TestUnlinkMappingEndpoint:
    """DELETE /api/v1/tracks/{track_id}/mappings/{mapping_id} unlinks a mapping."""

    async def test_unlink_returns_result(self, client: httpx2.AsyncClient) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)

        response = await client.delete(
            f"/api/v1/tracks/{track_id}/mappings/{mapping_id}"
        )

        assert response.status_code == 200
        body = response.json()
        assert body["deleted_mapping_id"] == str(mapping_id)
        # Last mapping → orphan track created
        assert body["orphan_track_id"] is not None

    async def test_nonexistent_mapping_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, _ = await _create_track_with_mapping(client)

        response = await client.delete(
            f"/api/v1/tracks/{track_id}/mappings/{nonexistent_id()}"
        )

        assert response.status_code == 404

    async def test_track_id_mismatch_returns_400(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)
        other_id = await _create_bare_track(client, "Other")

        response = await client.delete(
            f"/api/v1/tracks/{other_id}/mappings/{mapping_id}"
        )

        assert response.status_code == 400


class TestSetPrimaryMappingEndpoint:
    """PATCH /api/v1/tracks/{track_id}/mappings/{mapping_id}/primary sets primary."""

    async def test_set_primary_promotes_the_mapping(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, first_mapping_id = await _create_track_with_mapping(client)
        second_mapping_id = await _add_spotify_mapping(
            track_id, "spotify:second", match_method="direct"
        )

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{second_mapping_id}/primary"
        )

        assert response.status_code == 200
        body = response.json()
        assert body["id"] == str(track_id)
        primaries = {
            m["mapping_id"]: m["is_primary"] for m in body["connector_mappings"]
        }
        # One primary per connector: promoting the second deposes the first.
        assert primaries == {
            str(first_mapping_id): False,
            str(second_mapping_id): True,
        }

    async def test_nonexistent_mapping_returns_404(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, _ = await _create_track_with_mapping(client)

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{nonexistent_id()}/primary"
        )

        assert response.status_code == 404

    async def test_track_id_mismatch_returns_400(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)
        other_id = await _create_bare_track(client, "Other")

        response = await client.patch(
            f"/api/v1/tracks/{other_id}/mappings/{mapping_id}/primary"
        )

        assert response.status_code == 400

    async def test_stale_id_mapping_returns_400_and_keeps_the_primary(
        self, client: httpx2.AsyncClient
    ) -> None:
        """A stale-id cache row can never be primary: the reset election rolls
        back instead of leaving the pair deposed, and the request is refused
        as a validation error — not 200 with a silently vacated primary, not
        500."""
        track_id, live_mapping_id = await _create_track_with_mapping(client)
        stale_mapping_id = await _add_stale_id_mapping(track_id, "spotify:dead")

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{stale_mapping_id}/primary"
        )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
        body = (await client.get(f"/api/v1/tracks/{track_id}")).json()
        primaries = [
            m["mapping_id"] for m in body["connector_mappings"] if m["is_primary"]
        ]
        assert primaries == [str(live_mapping_id)]


class TestConfirmMappingEndpoint:
    """PATCH /api/v1/tracks/{track_id}/mappings/{mapping_id}/confirm pins a match."""

    async def test_the_match_counts_as_made_by_hand(
        self, client: httpx2.AsyncClient
    ) -> None:
        """It stays the main one beside a surer match, and a second time is no error."""
        track_id, mapping_id = await _create_track_with_mapping(client, confidence=60)
        _ = await _add_spotify_mapping(
            track_id, "spotify:second", match_method="direct"
        )

        for _ in range(2):
            response = await client.patch(
                f"/api/v1/tracks/{track_id}/mappings/{mapping_id}/confirm"
            )
            assert response.status_code == 200
            matches = {
                m["connector_track_id"]: (m["origin"], m["is_primary"], m["confidence"])
                for m in response.json()["connector_mappings"]
            }
            assert matches == {
                "spotify:test123": ("manual_override", True, 60),
                "spotify:second": ("automatic", False, 100),
            }
            [mapping_id] = [
                m["mapping_id"]
                for m in response.json()["connector_mappings"]
                if m["origin"] == "manual_override"
            ]

    async def test_an_open_review_of_the_same_pair_is_answered(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)
        other_id = await _create_bare_track(client, "Other")
        await _queue_reviews(mapping_id, track_id, other_id)

        response = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{mapping_id}/confirm"
        )

        assert response.status_code == 200
        reviews = (await client.get("/api/v1/reviews")).json()["data"]
        assert [review["track_id"] for review in reviews] == [str(other_id)]

    async def test_a_match_that_is_not_there(self, client: httpx2.AsyncClient) -> None:
        track_id, mapping_id = await _create_track_with_mapping(client)
        other_id = await _create_bare_track(client, "Other")

        gone = await client.patch(
            f"/api/v1/tracks/{track_id}/mappings/{nonexistent_id()}/confirm"
        )
        elsewhere = await client.patch(
            f"/api/v1/tracks/{other_id}/mappings/{mapping_id}/confirm"
        )

        assert (gone.status_code, elsewhere.status_code) == (404, 400)


class TestMappingExternalUrl:
    """``external_url`` is registry-declared, so the web renders links generically."""

    async def test_spotify_mapping_links_to_the_track_page(
        self, client: httpx2.AsyncClient
    ) -> None:
        track_id, _ = await _create_track_with_mapping(
            client, connector="spotify", external_id="4cOdK2wGLETKBW3PvgPWqT"
        )

        body = (await client.get(f"/api/v1/tracks/{track_id}")).json()

        mapping = next(
            m for m in body["connector_mappings"] if m["connector_name"] == "spotify"
        )
        assert (
            mapping["external_url"]
            == "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        )

    @pytest.mark.parametrize(
        ("token", "url"),
        [
            (
                StoredToken(access_token="mut", extra_data={"storefront": "nz"}),
                "https://music.apple.com/nz/song/1440806768",
            ),
            (None, None),
        ],
        ids=["country known", "not signed in"],
    )
    async def test_an_apple_song_opens_in_the_users_country(
        self, client: httpx2.AsyncClient, token: StoredToken | None, url: str | None
    ) -> None:
        """An id of one country's catalog can lead nowhere in another, so there is no
        link while nobody knows the country."""
        if token is not None:
            await get_token_storage().save_token("apple", TEST_USER_ID, token)
        track_id, _ = await _create_track_with_mapping(
            client, connector="apple", external_id="1440806768"
        )

        body = (await client.get(f"/api/v1/tracks/{track_id}")).json()

        [mapping] = body["connector_mappings"]
        assert mapping["external_url"] == url

    async def test_connector_without_a_url_hook_is_null(
        self, client: httpx2.AsyncClient
    ) -> None:
        # Last.fm identifies tracks by an "artist::title" composite, which
        # addresses no page — a guessed URL would be worse than none.
        track_id, _ = await _create_track_with_mapping(
            client, connector="lastfm", external_id="aphex twin::xtal"
        )

        body = (await client.get(f"/api/v1/tracks/{track_id}")).json()

        mapping = next(
            m for m in body["connector_mappings"] if m["connector_name"] == "lastfm"
        )
        assert mapping["external_url"] is None
