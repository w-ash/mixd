"""The assistant can't make a playlist public without a word on the card.

A public playlist shows on the user's profile with their name, and a service can
refuse to make it private again.
"""

from uuid import UUID

import pytest

from src.application.chat.protocols import ToolContext
from src.application.tools.registry import execute_tool

from .conftest import PUBLIC

pytestmark = pytest.mark.usefixtures("store")

PRIVATE = UUID(int=101)


def _definition(**config: object) -> dict[str, object]:
    return {
        "id": "wf",
        "name": "Mix",
        "description": "",
        "version": "1.0",
        "tasks": [
            {"id": "src", "type": "source.played_tracks", "config": {}, "upstream": []},
            {
                "id": "dest",
                "type": "destination.create_playlist",
                "config": {"name": "Mix", **config},
                "upstream": ["src"],
            },
        ],
    }


async def _details(tool: str, tool_input: dict[str, object]) -> dict[str, object]:
    proposal = await execute_tool(tool, tool_input, ToolContext(user_id="user-7"))
    return proposal["details"]


_PUBLIC_STEP = _definition(connector="apple", public=True)


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("save_workflow", {"workflow_def": _PUBLIC_STEP}),
        (
            "save_workflow",
            {"workflow_def": _PUBLIC_STEP, "workflow_id": str(PRIVATE)},
        ),
        # It was public before, and the save keeps it.
        ("save_workflow", {"workflow_def": _PUBLIC_STEP, "workflow_id": str(PUBLIC)}),
        ("run_workflow", {"workflow_id": str(PUBLIC)}),
        (
            "manage_workflow",
            {"operation": "instantiate", "workflow_def": _PUBLIC_STEP},
        ),
        ("manage_workflow", {"operation": "duplicate", "workflow_id": str(PUBLIC)}),
        (
            "manage_workflow",
            {
                "operation": "revert_version",
                "workflow_id": str(PRIVATE),
                "version": 2,
            },
        ),
        (
            "manage_schedule",
            {"operation": "upsert", "workflow_id": str(PUBLIC), "hour": 9},
        ),
        (
            "manage_schedule",
            {"operation": "toggle", "workflow_id": str(PUBLIC), "enabled": True},
        ),
    ],
)
async def test_the_card_warns_of_a_public_playlist(
    tool: str,
    tool_input: dict[str, object],
) -> None:
    warning = (await _details(tool, tool_input))["warning"]

    assert "makes a public playlist on Apple Music" in str(warning)
    # In the service's own words.
    assert "on your profile and in search, with your name" in str(warning)


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("save_workflow", {"workflow_def": _definition(connector="apple")}),
        (
            "save_workflow",
            {"workflow_def": _definition(connector="apple", public=False)},
        ),
        # Nowhere, and at a service without the choice, it is private.
        ("save_workflow", {"workflow_def": _definition(public=True)}),
        (
            "save_workflow",
            {"workflow_def": _definition(connector="spotify", public=True)},
        ),
        ("run_workflow", {"workflow_id": str(PRIVATE)}),
        (
            "manage_schedule",
            {"operation": "toggle", "workflow_id": str(PUBLIC), "enabled": False},
        ),
    ],
)
async def test_the_card_is_quiet_about_a_private_one(
    tool: str,
    tool_input: dict[str, object],
) -> None:
    assert "warning" not in await _details(tool, tool_input)


async def test_a_save_says_that_the_playlists_become_public() -> None:
    line = "From now on it makes a public playlist"

    turned = await _details(
        "save_workflow", {"workflow_def": _PUBLIC_STEP, "workflow_id": str(PRIVATE)}
    )
    kept = await _details(
        "save_workflow", {"workflow_def": _PUBLIC_STEP, "workflow_id": str(PUBLIC)}
    )

    assert line in turned["changes"]
    assert line not in kept["changes"]


async def test_a_run_is_for_the_version_that_the_card_showed() -> None:
    details = await _details("run_workflow", {"workflow_id": str(PRIVATE)})

    assert details["definition_version"] == 4
