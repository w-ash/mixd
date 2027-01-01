"""The routes of the playlist rules, from the request down to the tables."""

from datetime import UTC, datetime
import time
from uuid import UUID, uuid7

import httpx2
import pytest

from src.application.runner import execute_use_case
from src.application.services.connector_playlist_sync_service import (
    forget_playlist_access,
)
from src.application.services.operation_run_recorder import start_run
from src.config.constants import SSEConstants
from src.domain.entities.playlist_assignment import (
    PlaylistAssignmentMember,
)
from src.domain.entities.preference import TrackPreference
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    get_token_storage,
)
from tests.fixtures import make_connector_playlist, make_track
from tests.fixtures.db_seeds import commit_playlist_rule
from tests.fixtures.tenants import TEST_USER_ID

_RULES = "/api/v1/playlist-assignments"


async def _seen(
    user_id: str,
    name: str,
    connector: str = "spotify",
    *,
    listed: bool = False,
    identifier: str | None = None,
) -> str:
    """A playlist that the user's account has shown them, alone or in its list."""
    playlist = make_connector_playlist(
        [],
        id=uuid7(),
        connector_name=connector,
        connector_playlist_identifier=identifier or name,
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
    assert body["sync"] == "started"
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
        "unreadable_since": None,
    }


async def test_a_sync_that_runs_already_leaves_the_rule_to_the_next_one(signed_in):
    playlist = await _seen(TEST_USER_ID, "a")
    operation_type = "sync:spotify:playlist_rules"
    run_id = await start_run(user_id=TEST_USER_ID, operation_type=operation_type)

    response = await signed_in.post(_RULES, json=_body(playlist))

    assert response.status_code == 202
    body = response.json()
    assert (body["sync"], body["operation"]) == ("running", None)
    assert await _stored(signed_in) == [("a", "star")]
    runs = await signed_in.get("/api/v1/operation-runs")
    assert [run["id"] for run in runs.json()["data"]] == [str(run_id)]


async def test_a_sync_that_cannot_start_hides_no_saved_rule(signed_in, monkeypatch):
    """As many operations as the server allows are running."""
    monkeypatch.setattr(SSEConstants, "MAX_CONCURRENT_OPERATIONS", 0)
    playlist = await _seen(TEST_USER_ID, "a")

    response = await signed_in.post(_RULES, json=_body(playlist))

    assert response.status_code == 202
    body = response.json()
    assert (body["sync"], body["operation"]) == ("not_started", None)
    assert await _stored(signed_in) == [("a", "star")]


async def _rated_by_rule(rule_id: str) -> None:
    """The rule has rated one song, as a run would have done."""
    now = datetime.now(UTC)

    async def save(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            song = await uow.get_track_repository().save_track(
                make_track(user_id=TEST_USER_ID)
            )
            await uow.get_preference_repository().set_preferences(
                [
                    TrackPreference(
                        user_id=TEST_USER_ID,
                        track_id=song.id,
                        state="star",
                        source="playlist_assignment",
                        preferred_at=now,
                    )
                ],
                user_id=TEST_USER_ID,
            )
            await uow.get_playlist_assignment_repository().record_run(
                [UUID(rule_id)],
                [
                    PlaylistAssignmentMember(
                        user_id=TEST_USER_ID,
                        assignment_id=UUID(rule_id),
                        track_id=song.id,
                    )
                ],
                at=now,
                playlist_name="a",
                user_id=TEST_USER_ID,
            )
            await uow.commit()

    await execute_use_case(save, user_id=TEST_USER_ID)


async def test_a_rule_that_is_there_stays_and_needs_no_choice(signed_in):
    playlist = await _seen(TEST_USER_ID, "a")
    first = (await signed_in.post(_RULES, json=_body(playlist))).json()

    again = await signed_in.post(_RULES, json=_body(playlist))

    assert again.status_code == 202
    assert again.json()["assignments"] == first["assignments"]
    assert again.json()["changed_count"] == 0


async def test_another_rating_needs_the_choice_that_the_preview_asks_for(signed_in):
    playlist = await _seen(TEST_USER_ID, "a")
    [rule] = (await signed_in.post(_RULES, json=_body(playlist))).json()["assignments"]
    await _rated_by_rule(rule["id"])

    asked = await signed_in.post(
        f"{_RULES}/preview",
        json={"connector_playlist_ids": [playlist], "action_value": "yah"},
    )
    assert asked.status_code == 200
    assert asked.json() == {
        "replaces": [
            {
                "connector_playlist_id": playlist,
                "playlist_name": "a",
                "action_value": "star",
            }
        ],
        "song_count": 1,
    }

    refused = await signed_in.post(_RULES, json=_body(playlist, value="yah"))
    assert refused.status_code == 422
    assert await _stored(signed_in) == [("a", "star")]

    made = await signed_in.post(
        _RULES, json=_body(playlist, value="yah") | {"replaced_ratings": "change"}
    )
    assert made.status_code == 202
    assert made.json()["changed_count"] == 1
    assert await _stored(signed_in) == [("a", "yah")]


async def test_a_preview_without_a_rule_has_nothing_to_ask(signed_in):
    own, others = await _seen(TEST_USER_ID, "a"), await _seen("somebody", "b")
    url = f"{_RULES}/preview"

    def body(playlist: str, value: str = "yah") -> dict[str, object]:
        return {"connector_playlist_ids": [playlist], "action_value": value}

    empty = await signed_in.post(url, json=body(own))
    assert empty.json() == {"replaces": [], "song_count": 0}
    assert (await signed_in.post(url, json=body(others))).status_code == 404
    assert (await signed_in.post(url, json=body(own, "love"))).status_code == 422


async def test_a_removed_rule_comes_back_as_it_was(signed_in):
    """Once is enough. It starts no sync."""
    playlist = await _seen(TEST_USER_ID, "a")
    [rule] = (await signed_in.post(_RULES, json=_body(playlist))).json()["assignments"]
    await _rated_by_rule(rule["id"])
    before = (await signed_in.get(_RULES)).json()
    runs = len((await signed_in.get("/api/v1/operation-runs")).json()["data"])
    _ = await signed_in.delete(f"{_RULES}/{rule['id']}")

    for _again in range(2):
        back = await signed_in.post(f"{_RULES}/{rule['id']}/restore")
        assert back.status_code == 200
        assert back.json() == before["data"][0]
        assert back.json()["song_count"] == 1

    assert (await signed_in.get(_RULES)).json() == before
    after = await signed_in.get("/api/v1/operation-runs")
    assert len(after.json()["data"]) == runs


async def test_a_rule_comes_back_where_the_account_lost_the_playlist(client):
    """Nobody has to be signed in."""
    playlist = await _seen(TEST_USER_ID, "a")
    rule_id = await commit_playlist_rule(TEST_USER_ID, UUID(playlist), "add_tag", "gym")
    _ = await client.delete(f"{_RULES}/{rule_id}")
    await forget_playlist_access("spotify", user_id=TEST_USER_ID)

    back = await client.post(f"{_RULES}/{rule_id}/restore")

    assert back.status_code == 200
    assert (back.json()["id"], back.json()["accessible"]) == (str(rule_id), False)


async def test_a_rule_keeps_the_name_of_a_playlist_that_left_the_account(signed_in):
    """The user's own, not what somebody else's account says now."""
    playlist = await _seen(TEST_USER_ID, "Road Trip", identifier="3pl")
    _ = await signed_in.post(_RULES, json=_body(playlist))
    _ = await _seen(TEST_USER_ID, "Still there", identifier="4pl", listed=True)
    await forget_playlist_access("spotify", user_id=TEST_USER_ID)
    _ = await _seen("somebody", "Secret", identifier="3pl")
    _ = await _seen(TEST_USER_ID, "Still there", identifier="4pl", listed=True)

    [rule] = (await signed_in.get(_RULES)).json()["data"]
    picker = await signed_in.get("/api/v1/connectors/spotify/playlists")

    assert (rule["playlist_name"], rule["accessible"]) == ("Road Trip", False)
    shown = {p["name"]: p["accessible"] for p in picker.json()["data"]}
    assert shown == {"Still there": True, "Road Trip": False}


async def test_a_rule_whose_place_is_taken_does_not_come_back(signed_in):
    """By another rating. The same rule, made again, is there already."""
    playlist = await _seen(TEST_USER_ID, "a")
    [old] = (await signed_in.post(_RULES, json=_body(playlist))).json()["assignments"]
    _ = await signed_in.delete(f"{_RULES}/{old['id']}")
    made = await signed_in.post(_RULES, json=_body(playlist, value="yah"))
    [new] = made.json()["assignments"]

    refused = await signed_in.post(f"{_RULES}/{old['id']}/restore")
    assert refused.status_code == 409
    assert await _stored(signed_in) == [("a", "yah")]

    _ = await signed_in.delete(f"{_RULES}/{new['id']}")
    [same] = (await signed_in.post(_RULES, json=_body(playlist))).json()["assignments"]
    there = await signed_in.post(f"{_RULES}/{old['id']}/restore")
    assert (there.status_code, there.json()["id"]) == (200, same["id"])
    assert await _stored(signed_in) == [("a", "star")]


async def test_a_rule_that_nobody_or_somebody_else_had_does_not_come_back(client):
    playlist = await _seen("somebody", "b")
    others = await commit_playlist_rule("somebody", UUID(playlist), "add_tag", "gym")

    for rule_id in (others, uuid7()):
        response = await client.post(f"{_RULES}/{rule_id}/restore")
        assert response.status_code == 404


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
