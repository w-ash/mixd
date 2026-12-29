"""The routes of the playlist rules, from the request down to the tables."""

import time
from uuid import UUID, uuid7

import httpx2
import pytest

from src.application.runner import execute_use_case
from src.application.services.operation_run_recorder import start_run
from src.config.constants import SSEConstants
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from tests.fixtures import make_connector_playlist
from tests.fixtures.tenants import TEST_USER_ID

_RULES = "/api/v1/playlist-assignments"


async def _seen(
    user_id: str, name: str, connector: str = "spotify", *, listed: bool = False
) -> str:
    """A playlist that the user's account has shown them, alone or in its list."""
    playlist = make_connector_playlist(
        [],
        id=uuid7(),
        connector_name=connector,
        connector_playlist_identifier=name,
        name=name,
        cover_url=f"https://img/{name}",
    )

    async def save(uow: UnitOfWorkProtocol) -> UUID:
        async with uow:
            repo = uow.get_connector_playlist_repository()
            if listed:
                await repo.replace_user_listing(connector, [playlist], user_id=user_id)
            stored = await repo.upsert_model(playlist, user_id=user_id)
            await uow.commit()
            return stored.id

    return str(await execute_use_case(save, user_id=user_id))


@pytest.fixture
async def signed_in(client: httpx2.AsyncClient) -> httpx2.AsyncClient:
    await get_token_storage().save_token(
        "spotify",
        TEST_USER_ID,
        StoredToken(
            access_token="tok",
            refresh_token="ref",
            expires_at=int(time.time()) + 3600,
            scope="playlist-read-private playlist-read-collaborative",
        ),
    )
    return client


def _body(*playlists: str, value: str = "star") -> dict[str, object]:
    return {
        "connector_playlist_ids": list(playlists),
        "action_type": "set_preference",
        "action_value": value,
    }


async def _stored(client: httpx2.AsyncClient) -> list[tuple[str, str]]:
    data = (await client.get(_RULES)).json()["data"]
    return [(rule["playlist_name"], rule["action_value"]) for rule in data]


async def test_one_rule_for_several_playlists_starts_the_sync(signed_in):
    playlists = [await _seen(TEST_USER_ID, name) for name in ("b", "a")]

    response = await signed_in.post(_RULES, json=_body(*playlists))

    assert response.status_code == 202
    body = response.json()
    assert [r["playlist_name"] for r in body["assignments"]] == ["a", "b"]
    run = await signed_in.get(f"/api/v1/operation-runs/{body['operation']['run_id']}")
    assert run.json()["operation_type"] == "sync:spotify:playlist_rules"
    [first, _] = (await signed_in.get(_RULES)).json()["data"]
    assert first == {
        "id": body["assignments"][0]["id"],
        "connector_name": "spotify",
        "connector_playlist_id": playlists[1],
        "playlist_name": "a",
        "image_url": "https://img/a",
        "action_type": "set_preference",
        "action_value": "star",
        "song_count": 0,
        "last_run_at": None,
        "accessible": True,
    }


async def test_a_sync_that_runs_already_leaves_the_rule_to_the_next_one(signed_in):
    playlist = await _seen(TEST_USER_ID, "a")
    operation_type = "sync:spotify:playlist_rules"
    run_id = await start_run(user_id=TEST_USER_ID, operation_type=operation_type)

    response = await signed_in.post(_RULES, json=_body(playlist))

    assert response.status_code == 202
    assert response.json()["operation"] is None
    assert await _stored(signed_in) == [("a", "star")]
    runs = await signed_in.get("/api/v1/operation-runs")
    assert [run["id"] for run in runs.json()["data"]] == [str(run_id)]


async def test_a_sync_that_cannot_start_hides_no_saved_rule(signed_in, monkeypatch):
    """As many operations as the server allows are running."""
    monkeypatch.setattr(SSEConstants, "MAX_CONCURRENT_OPERATIONS", 0)
    playlist = await _seen(TEST_USER_ID, "a")

    response = await signed_in.post(_RULES, json=_body(playlist))

    assert response.status_code == 202
    assert response.json()["operation"] is None
    assert await _stored(signed_in) == [("a", "star")]


async def test_the_request_can_leave_the_songs_that_are_there(signed_in):
    playlist = await _seen(TEST_USER_ID, "a")

    for later in (True, False):
        value = "star" if later else "yah"
        response = await signed_in.post(
            _RULES,
            json=_body(playlist, value=value) | {"only_songs_added_later": later},
        )
        assert response.status_code == 202

        async def read(uow: UnitOfWorkProtocol) -> list[bool]:
            async with uow:
                rules = await uow.get_playlist_assignment_repository().list_for_user(
                    user_id=TEST_USER_ID
                )
                return [rule.only_songs_added_later for rule in rules]

        assert await execute_use_case(read, user_id=TEST_USER_ID) == [later]


async def test_a_rule_that_is_there_stays_and_another_rating_replaces_it(signed_in):
    playlist = await _seen(TEST_USER_ID, "a")
    first = (await signed_in.post(_RULES, json=_body(playlist))).json()

    again = await signed_in.post(_RULES, json=_body(playlist))
    assert again.json()["assignments"] == first["assignments"]

    other = await signed_in.post(_RULES, json=_body(playlist, value="yah"))
    assert other.status_code == 202
    assert await _stored(signed_in) == [("a", "yah")]


async def test_playlists_of_two_services_make_no_rule(signed_in):
    mixed = [
        await _seen(TEST_USER_ID, "a"),
        await _seen(TEST_USER_ID, "b", "apple"),
    ]

    response = await signed_in.post(_RULES, json=_body(*mixed))

    assert response.status_code == 422
    assert await _stored(signed_in) == []


async def test_a_playlist_that_only_somebody_else_has_seen_makes_no_rule(signed_in):
    own, others = await _seen(TEST_USER_ID, "a"), await _seen("somebody", "b")

    response = await signed_in.post(_RULES, json=_body(own, others))

    assert response.status_code == 404
    assert await _stored(signed_in) == []


async def test_without_a_sign_in_no_rule_is_made(client):
    playlist = await _seen(TEST_USER_ID, "a")

    response = await client.post(_RULES, json=_body(playlist))

    assert response.status_code == 409
    assert await _stored(client) == []


async def test_a_rule_can_be_removed_once(signed_in):
    playlist = await _seen(TEST_USER_ID, "a")
    [rule] = (await signed_in.post(_RULES, json=_body(playlist))).json()["assignments"]

    gone = await signed_in.delete(f"{_RULES}/{rule['id']}")
    again = await signed_in.delete(f"{_RULES}/{rule['id']}")

    assert (gone.status_code, again.status_code) == (204, 404)
    assert await _stored(signed_in) == []


@pytest.mark.parametrize(
    ("action_type", "value"), [("set_preference", "love"), ("add_tag", "bad/tag")]
)
async def test_a_value_that_is_no_rating_or_tag_is_refused(
    signed_in, action_type: str, value: str
):
    playlist = await _seen(TEST_USER_ID, "a")

    response = await signed_in.post(
        _RULES, json=_body(playlist, value=value) | {"action_type": action_type}
    )

    assert response.status_code == 422
    assert await _stored(signed_in) == []


async def test_the_list_of_playlists_shows_the_rules_of_each(signed_in):
    """A tag is stored in its one spelling. A removed rule is gone from the row."""

    async def rows() -> set[tuple[str, str]]:
        listed = await signed_in.get("/api/v1/connectors/spotify/playlists")
        [row] = listed.json()["data"]
        return {
            (a["action_type"], a["action_value"]) for a in row["current_assignments"]
        }

    playlist = await _seen(TEST_USER_ID, "a", listed=True)
    assert await rows() == set()
    star = await signed_in.post(_RULES, json=_body(playlist))
    tag = _body(playlist, value="Mood:Chill") | {"action_type": "add_tag"}
    _ = await signed_in.post(_RULES, json=tag)
    assert await rows() == {("set_preference", "star"), ("add_tag", "mood:chill")}

    [rule] = star.json()["assignments"]
    _ = await signed_in.delete(f"{_RULES}/{rule['id']}")
    assert await rows() == {("add_tag", "mood:chill")}
