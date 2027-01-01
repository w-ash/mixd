"""What each write tool puts on its confirmation card.

One table for all of them: the user approves on the words of the card, so it
names the target, never shows an id, and says on the button what happens.
"""

import re
from uuid import UUID

import pytest

from src.application.chat.protocols import ToolContext
from src.application.chat.user_data import strip_user_data
from src.application.tools.registry import TOOLS, execute_tool
from src.domain.exceptions import ToolExecutionError
from tests.fixtures import InMemoryPendingActionStore

from .conftest import ABSENT, ENTRIES

A, B, C = (str(UUID(int=n)) for n in (101, 102, 103))
GONE = str(ABSENT)
ENTRY_IDS = [str(entry_id) for entry_id in ENTRIES]
DEFINITION = {
    "id": "wf",
    "name": "Chill Weekend",
    "description": "",
    "version": "1.0",
    "tasks": [
        {"id": "src", "type": "source.played_tracks", "config": {}, "upstream": []},
        {
            "id": "dest",
            "type": "destination.create_playlist",
            "config": {"name": "Chill Weekend"},
            "upstream": ["src"],
        },
    ],
}

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-")

# (tool, input, title, button). "Track …" stands for a generated track title.
CARDS: list[tuple[str, dict[str, object], str, str]] = [
    (
        "mark_playing_song",
        {"tag": "mood:rainy"},
        "Tag “Airbag” with “mood:rainy”",
        "Add tag",
    ),
    (
        "mark_playing_song",
        {"preference": "star"},
        "Set “Airbag” to star",
        "Set to star",
    ),
    (
        "manage_playlist",
        {"operation": "create", "name": "Focus"},
        "Create playlist “Focus”",
        "Create playlist",
    ),
    (
        "manage_playlist",
        {"operation": "update", "playlist_id": A, "name": "Focus"},
        "Update playlist “Star Rotation”",
        "Update playlist",
    ),
    (
        "manage_playlist",
        {"operation": "delete", "playlist_id": A},
        "Delete playlist “Star Rotation”",
        "Delete playlist",
    ),
    (
        "manage_playlist_entries",
        {"operation": "add", "playlist_id": A, "track_ids": [B, C]},
        "Add 2 tracks to “Star Rotation”",
        "Add tracks",
    ),
    (
        "manage_playlist_entries",
        {"operation": "remove", "playlist_id": A, "entry_ids": ENTRY_IDS[:1]},
        "Remove 1 track from “Star Rotation”",
        "Remove track",
    ),
    (
        "manage_playlist_entries",
        {"operation": "reorder", "playlist_id": A, "entry_ids": ENTRY_IDS[::-1]},
        "Reorder “Star Rotation”",
        "Reorder playlist",
    ),
    (
        "manage_playlist_entries",
        {"operation": "repair", "playlist_id": A},
        "Repair “Star Rotation”",
        "Repair playlist",
    ),
    (
        "merge_tracks",
        {"winner_id": A, "loser_id": B},
        "Merge “Track …” into “Track …”",
        "Merge tracks",
    ),
    (
        "manage_track_matches",
        {
            "operation": "relink",
            "mapping_id": A,
            "new_track_id": B,
            "current_track_id": C,
        },
        "Move a Spotify match to “Track …”",
        "Move match",
    ),
    (
        "manage_track_matches",
        {"operation": "unlink", "mapping_id": A, "current_track_id": B},
        "Remove the Spotify match from “Track …”",
        "Remove match",
    ),
    (
        "manage_track_matches",
        {"operation": "set_primary", "mapping_id": A, "track_id": B},
        "Set the main Spotify match of “Track …”",
        "Set main match",
    ),
    (
        "manage_track_matches",
        {"operation": "resolve_review", "review_id": A, "action": "accept"},
        "Accept a suggested match",
        "Accept match",
    ),
    (
        "manage_track_matches",
        {
            "operation": "unreject",
            "connector_track_id": A,
            "candidate_track_id": B,
        },
        "Allow a match you rejected",
        "Allow match",
    ),
    (
        "manage_tags",
        {"operation": "tag", "track_id": A, "tag": "gym"},
        "Tag “Track …” with “gym”",
        "Add tag",
    ),
    (
        "manage_tags",
        {"operation": "untag", "track_id": A, "tag": "gym"},
        "Remove the tag “gym” from “Track …”",
        "Remove tag",
    ),
    (
        "manage_tags",
        {"operation": "batch_tag", "track_ids": [A, B], "tag": "gym"},
        "Tag 2 tracks with “gym”",
        "Tag tracks",
    ),
    (
        "manage_tags",
        {"operation": "rename", "source_tag": "chil", "target_tag": "chill"},
        "Rename the tag “chil” to “chill”",
        "Rename tag",
    ),
    (
        "manage_tags",
        {"operation": "merge", "source_tag": "chil", "target_tag": "chill"},
        "Merge the tag “chil” into “chill”",
        "Merge tags",
    ),
    (
        "manage_tags",
        {"operation": "delete", "tag": "gym"},
        "Delete the tag “gym”",
        "Delete tag",
    ),
    (
        "set_preferences",
        {"track_id": A, "state": "star"},
        "Set “Track …” to star",
        "Set to star",
    ),
    (
        "favorite_artist",
        {"artist_id": A, "is_favorited": False},
        "Remove “Mira Solene” from your favorites",
        "Remove favorite",
    ),
    (
        "manage_playlist_link",
        {
            "operation": "create",
            "playlist_id": A,
            "connector": "spotify",
            "identifier": "ext-1",
        },
        "Link “Star Rotation” to “Discover Weekly” on Spotify",
        "Link playlist",
    ),
    (
        "manage_playlist_link",
        {"operation": "update", "link_id": A, "direction": "push"},
        "Change how “Star Rotation” and “Star Rotation (Spotify)” on Spotify sync",
        "Change sync",
    ),
    (
        "manage_playlist_link",
        {"operation": "delete", "link_id": A},
        "Unlink “Star Rotation” and “Star Rotation (Spotify)” on Spotify",
        "Unlink playlists",
    ),
    (
        "manage_playlist_assignments",
        {
            "operation": "create",
            "connector_playlist_ids": [A],
            "action_type": "add_tag",
            "action_value": "mood:chill",
        },
        "Add a rule to “Discover Weekly” on Spotify",
        "Add rule",
    ),
    (
        "manage_playlist_assignments",
        {"operation": "delete", "assignment_id": A},
        "Delete a rule of “Discover Weekly”",
        "Delete rule",
    ),
    (
        "manage_playlist_assignments",
        {"operation": "restore", "assignment_id": A},
        "Restore a rule of “Discover Weekly”",
        "Restore rule",
    ),
    (
        "manage_connector_playlist",
        {"operation": "refresh", "connector": "spotify", "identifiers": ["a", "b"]},
        "Refresh 2 playlists from Spotify",
        "Refresh playlists",
    ),
    (
        "manage_workflow",
        {"operation": "instantiate", "workflow_def": DEFINITION},
        "Create workflow “Chill Weekend”",
        "Create workflow",
    ),
    (
        "manage_workflow",
        {"operation": "duplicate", "workflow_id": A},
        "Duplicate workflow “Weekly Obsessions”",
        "Duplicate workflow",
    ),
    (
        "manage_workflow",
        {"operation": "delete", "workflow_id": A},
        "Delete workflow “Weekly Obsessions”",
        "Delete workflow",
    ),
    (
        "manage_workflow",
        {"operation": "revert_version", "workflow_id": A, "version": 2},
        "Restore workflow “Weekly Obsessions” to version 2",
        "Restore version",
    ),
    (
        "manage_schedule",
        {"operation": "upsert", "workflow_id": A, "hour": 9, "day_of_week": 0},
        "Schedule “Weekly Obsessions”",
        "Set schedule",
    ),
    (
        "manage_schedule",
        {"operation": "toggle", "sync_target": "lastfm:plays", "enabled": False},
        "Pause the schedule of Last.fm plays",
        "Pause schedule",
    ),
    (
        "manage_schedule",
        {"operation": "delete", "workflow_id": A},
        "Delete the schedule of “Weekly Obsessions”",
        "Delete schedule",
    ),
    (
        "save_workflow",
        {"workflow_def": DEFINITION},
        "Create workflow “Chill Weekend”",
        "Save workflow",
    ),
    (
        "run_workflow",
        {"workflow_id": A},
        "Run workflow “Weekly Obsessions”",
        "Run workflow",
    ),
    (
        "import_connector_playlists",
        {"connector": "spotify", "identifiers": ["a"]},
        "Import 1 playlist from Spotify",
        "Import playlist",
    ),
    (
        "sync_playlist_link",
        {"link_id": A},
        "Sync “Star Rotation” and “Star Rotation (Spotify)” on Spotify",
        "Sync playlists",
    ),
    (
        "run_sync",
        {"target": "spotify:likes"},
        "Sync Spotify likes",
        "Start sync",
    ),
    ("rebuild_play_history", {}, "Rebuild your play history", "Rebuild history"),
    ("mint_artists", {}, "Create artists from every track", "Create artists"),
]

ABSENT_TARGETS: list[tuple[str, dict[str, object]]] = [
    ("manage_playlist", {"operation": "update", "playlist_id": GONE, "name": "X"}),
    ("manage_playlist", {"operation": "delete", "playlist_id": GONE}),
    (
        "manage_playlist_entries",
        {"operation": "add", "playlist_id": A, "track_ids": [B, GONE]},
    ),
    (
        "manage_playlist_entries",
        {"operation": "remove", "playlist_id": A, "entry_ids": [B]},
    ),
    (
        "manage_playlist_entries",
        {"operation": "reorder", "playlist_id": A, "entry_ids": ENTRY_IDS[:1]},
    ),
    ("manage_playlist_entries", {"operation": "repair", "playlist_id": GONE}),
    ("merge_tracks", {"winner_id": A, "loser_id": GONE}),
    (
        "manage_track_matches",
        {"operation": "unlink", "mapping_id": GONE, "current_track_id": A},
    ),
    (
        "manage_track_matches",
        {"operation": "resolve_review", "review_id": GONE, "action": "reject"},
    ),
    (
        "manage_track_matches",
        {
            "operation": "unreject",
            "connector_track_id": GONE,
            "candidate_track_id": A,
        },
    ),
    ("manage_tags", {"operation": "tag", "track_id": GONE, "tag": "gym"}),
    ("manage_tags", {"operation": "delete", "tag": "absent"}),
    ("set_preferences", {"operation": "set", "track_id": GONE, "state": "yah"}),
    ("favorite_artist", {"artist_id": GONE}),
    ("manage_playlist_link", {"operation": "delete", "link_id": GONE}),
    (
        "manage_playlist_link",
        {
            "operation": "create",
            "playlist_id": A,
            "connector": "napster",
            "identifier": "x",
        },
    ),
    (
        "manage_playlist_assignments",
        {
            "operation": "create",
            "connector_playlist_ids": [A, GONE],
            "action_type": "add_tag",
            "action_value": "gym",
        },
    ),
    ("manage_playlist_assignments", {"operation": "delete", "assignment_id": GONE}),
    ("manage_playlist_assignments", {"operation": "restore", "assignment_id": GONE}),
    ("manage_workflow", {"operation": "delete", "workflow_id": GONE}),
    (
        "manage_workflow",
        {"operation": "revert_version", "workflow_id": A, "version": 99},
    ),
    ("manage_schedule", {"operation": "upsert", "workflow_id": GONE, "hour": 9}),
    ("run_workflow", {"workflow_id": GONE}),
    ("sync_playlist_link", {"link_id": GONE}),
]


def _ids(case: tuple[str, dict[str, object], *tuple[str, ...]]) -> str:
    return f"{case[0]}-{case[1].get('operation', '')}"


def test_every_write_tool_has_a_card_here() -> None:
    writes = {spec.name for spec in TOOLS if spec.kind == "write"}

    assert {tool for tool, *_ in CARDS} == writes


@pytest.mark.parametrize("case", CARDS, ids=_ids)
async def test_the_card_names_its_target(
    case: tuple[str, dict[str, object], str, str],
    store: InMemoryPendingActionStore,
    library: set[str | None],
) -> None:
    tool, tool_input, title, button = case
    proposal = await execute_tool(tool, tool_input, ToolContext(user_id="user-7"))

    card = strip_user_data(proposal)
    details = card["details"]
    shown = [
        card["description"],
        *details.get("changes", []),
        details.get("warning", ""),
    ]
    assert re.sub(r"Track \w{4}", "Track …", card["description"]) == title
    assert card["confirm_label"] == button
    assert not _UUID_RE.search(" ".join(shown))
    assert library <= {"user-7"}
    if warning := details.get("warning"):
        assert re.fullmatch(r"[A-Z].*\.", warning)

    # For the model, every name in those words is marked as data.
    for text in [
        proposal["description"],
        *proposal["details"].get("changes", []),
        proposal["details"].get("warning", ""),
    ]:
        for name in re.findall(r"“(.*?)”", text):
            assert re.fullmatch(r"<user_data>[^<]*</user_data>", name)


@pytest.mark.parametrize("case", ABSENT_TARGETS, ids=_ids)
async def test_a_target_that_does_not_exist_is_refused(
    case: tuple[str, dict[str, object]], store: InMemoryPendingActionStore
) -> None:
    tool, tool_input = case
    with pytest.raises(ToolExecutionError):
        await execute_tool(tool, tool_input, ToolContext(user_id="user-7"))

    assert not store._actions


async def test_a_long_list_says_how_many_it_leaves_out(
    store: InMemoryPendingActionStore,
) -> None:
    track_ids = [str(UUID(int=n)) for n in range(1, 8)]
    proposal = await execute_tool(
        "manage_tags",
        {"operation": "batch_tag", "track_ids": track_ids, "tag": "gym"},
        ToolContext(user_id="user-7"),
    )

    changes = proposal["details"]["changes"]
    assert len(changes) == 6
    assert changes[-1] == "and 2 more"


async def test_a_schedule_names_the_day_it_runs(
    store: InMemoryPendingActionStore,
) -> None:
    # Day 0 is Sunday.
    proposal = await execute_tool(
        "manage_schedule",
        {
            "operation": "upsert",
            "workflow_id": A,
            "hour": 9,
            "minute": 5,
            "day_of_week": 0,
            "timezone": "Europe/Oslo",
        },
        ToolContext(user_id="user-7"),
    )

    assert proposal["details"]["changes"] == [
        "It runs every Sunday at 09:05, Europe/Oslo"
    ]


async def test_a_sync_keeps_the_direction_that_its_card_shows(
    store: InMemoryPendingActionStore,
) -> None:
    # Stored as "the link's own", it would follow a change made before approval.
    proposal = await execute_tool(
        "sync_playlist_link", {"link_id": A}, ToolContext(user_id="user-7")
    )

    assert proposal["details"]["changes"] == ["Changes in Spotify come to Mixd"]
    assert proposal["details"]["direction_override"] == "pull"


async def test_an_export_of_likes_says_how_many_it_sends_and_takes_back(
    store: InMemoryPendingActionStore,
) -> None:
    """Likes on a thousand songs are hard to take back."""
    proposal = await execute_tool(
        "run_sync",
        {"target": "lastfm:likes_export", "limit": 100},
        ToolContext(user_id="user-7"),
    )

    assert proposal["details"]["changes"] == [
        "1,250 likes to send",
        "3 likes to take back, because the song was rated lower",
        "It stops after 100",
    ]


async def test_an_export_of_likes_can_only_take_back(
    store: InMemoryPendingActionStore,
) -> None:
    ctx = ToolContext(user_id="user-7")
    proposal = await execute_tool(
        "run_sync", {"target": "lastfm:likes_export", "limit": 0}, ctx
    )

    assert proposal["details"]["limit"] == 0
    assert proposal["details"]["changes"][-1] == "It sends none, and only takes back"
    with pytest.raises(ToolExecutionError, match="no limit below 1"):
        await execute_tool("run_sync", {"target": "spotify:likes", "limit": 0}, ctx)


@pytest.mark.parametrize(
    "asked",
    [
        {"operation": "upsert", "hour": 3},
        {"operation": "toggle", "enabled": True},
    ],
    ids=["set", "resume"],
)
async def test_a_schedule_that_sends_likes_says_how_many_and_what_else_happens(
    store: InMemoryPendingActionStore, asked: dict[str, object]
) -> None:
    proposal = await execute_tool(
        "manage_schedule",
        {"sync_target": "apple:likes_export"} | asked,
        ToolContext(user_id="user-7"),
    )

    [_, number, note] = proposal["details"]["changes"]
    assert number == "11,570 likes to send"
    assert "adds each song to your library" in note


async def test_a_schedule_of_the_rules_says_what_they_do(
    store: InMemoryPendingActionStore,
) -> None:
    proposal = await execute_tool(
        "manage_schedule",
        {"sync_target": "spotify:playlist_rules", "operation": "upsert", "hour": 3},
        ToolContext(user_id="user-7"),
    )

    assert proposal["details"]["changes"][1:] == [
        "Songs that are new in a playlist get its rating or tag",
        "Songs that left keep theirs",
    ]


async def test_a_pause_sends_nothing(store: InMemoryPendingActionStore) -> None:
    proposal = await execute_tool(
        "manage_schedule",
        {"sync_target": "apple:likes_export", "operation": "toggle", "enabled": False},
        ToolContext(user_id="user-7"),
    )

    assert proposal["details"]["changes"] == ["It keeps its times, and does not run"]


async def test_a_sync_of_the_rules_says_that_it_only_gives(
    store: InMemoryPendingActionStore,
) -> None:
    proposal = await execute_tool(
        "run_sync", {"target": "spotify:playlist_rules"}, ToolContext(user_id="user-7")
    )

    assert proposal["description"] == "Sync Spotify playlist rules"
    assert proposal["details"]["changes"] == [
        "Songs that are new in a playlist get its rating or tag",
        "Songs that left keep theirs",
    ]


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        (
            "import_connector_playlists",
            {"connector": "apple", "identifiers": ["p.1"], "sync_direction": "push"},
        ),
        (
            "manage_playlist_link",
            {
                "operation": "create",
                "playlist_id": A,
                "connector": "apple",
                "identifier": "p.1",
                "direction": "push",
            },
        ),
    ],
)
async def test_a_push_that_cant_work_gets_no_card(
    tool: str,
    tool_input: dict[str, object],
    store: InMemoryPendingActionStore,
    library: set[str | None],
) -> None:
    with pytest.raises(ToolExecutionError, match="Apple Music can take new songs"):
        await execute_tool(tool, tool_input, ToolContext(user_id="user-7"))
