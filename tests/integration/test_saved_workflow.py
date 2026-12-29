"""A workflow that a user saved keeps running, whatever builds its nodes."""

from collections.abc import Mapping
from functools import partial
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.workflows import context
from src.application.workflows.engine.executor import run_workflow
from src.domain.entities import Track
from src.domain.entities.shared import JsonValue
from src.domain.entities.workflow import parse_workflow_def
from src.domain.repositories.connector import ConnectorMappingSpec
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_track, make_track_preference, make_workflow
from tests.fixtures.tenants import TEST_USER_ID

# What the editor stored for a user.
_SAVED = {
    "id": "loud-and-clean",
    "name": "Loud and clean",
    "version": "1.0",
    "tasks": [
        {
            "id": "likes",
            "type": "source.preferred_tracks",
            "config": {"states": ["yah", "star"]},
            "upstream": [],
        },
        {
            "id": "explicit",
            "type": "enricher.spotify",
            "config": {},
            "upstream": ["likes"],
        },
        {
            "id": "plays",
            "type": "enricher.lastfm",
            "config": {},
            "upstream": ["explicit"],
        },
        {
            "id": "clean",
            "type": "filter.by_explicit",
            "config": {"keep": "clean"},
            "upstream": ["plays"],
        },
        {
            "id": "most_played",
            "type": "sorter.by_metric",
            "config": {"metric_name": "lastfm_user_playcount", "reverse": True},
            "upstream": ["clean"],
        },
        {
            "id": "playlist",
            "type": "destination.create_playlist",
            "config": {"name": "Loud and clean"},
            "upstream": ["most_played"],
        },
    ],
}


class _Knows:
    """A service that knows one thing about each song, by its title."""

    def __init__(self, field: str, values: Mapping[str, JsonValue]) -> None:
        self._field = field
        self._values = values

    async def get_external_track_data(
        self, tracks: list[Track], progress_callback: object = None
    ) -> dict[UUID, Mapping[str, JsonValue]]:
        return {track.id: {self._field: self._values[track.title]} for track in tracks}

    async def aclose(self) -> None: ...


async def test_a_workflow_with_the_enrichers_of_two_services_runs_unchanged(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    knows = {
        "spotify": _Knows("explicit", {"Rude": True, "Quiet": False, "Loud": False}),
        "lastfm": _Knows("lastfm_user_playcount", {"Rude": 90, "Quiet": 3, "Loud": 40}),
    }
    registry = {
        name: config | {"factory": partial(knows.__getitem__, name)}
        if name in knows
        else config
        for name, config in discover_connectors().items()
    }
    monkeypatch.setattr(discovery, "_connectors_cache", registry)

    async def on_the_session(work, *, user_id: str):
        return await work(get_unit_of_work(db_session))

    monkeypatch.setattr(context, "run_with_uow", on_the_session)
    uow = get_unit_of_work(db_session)
    for title in ("Rude", "Quiet", "Loud"):
        song = await uow.get_track_repository().save_track(
            make_track(title=title, connector_track_identifiers={})
        )
        _ = await uow.get_connector_repository().map_tracks_to_connectors([
            ConnectorMappingSpec(
                track=song,
                connector=service,
                connector_id=f"{service}-{title}",
                match_method="direct_import",
                confidence=100,
                primary=True,
            )
            for service in knows
        ])
        await uow.get_preference_repository().set_preferences(
            [make_track_preference(track_id=song.id)], user_id=TEST_USER_ID
        )
    saved = await uow.get_workflow_repository().save_workflow(
        make_workflow(definition=parse_workflow_def(_SAVED))
    )

    result = await run_workflow(saved.definition, user_id=TEST_USER_ID)

    assert [track.title for track in result.tracks] == ["Loud", "Quiet"]
