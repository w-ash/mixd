"""Unit tests for the ``manage_playlist_assignments`` two-phase write dispatcher.

``handle_manage_playlist_assignments`` proposes and
``exec_manage_playlist_assignments`` commits through the create / delete
use cases of playlist rules. The pending-action store is
swapped for a fresh instance per test so proposals don't leak, and
``execute_use_case`` is monkeypatched on the module under test so the commit
path never touches a database; the success paths run the real factory into a
patched use-case ``execute`` to see the Command the dispatcher built.
"""

from typing import ClassVar
from uuid import UUID, uuid4

import pytest

from src.application.chat.dispatchers import _common, assignments_write
from src.application.chat.pending_actions import PendingAction
from src.application.chat.protocols import ToolContext
from src.application.use_cases.create_playlist_assignments import (
    CreatePlaylistAssignmentsCommand,
    CreatePlaylistAssignmentsResult,
    CreatePlaylistAssignmentsUseCase,
)
from src.application.use_cases.delete_playlist_assignment import (
    DeletePlaylistAssignmentResult,
)
from src.application.use_cases.preview_playlist_assignments import (
    PreviewPlaylistAssignmentsResult,
    PreviewPlaylistAssignmentsUseCase,
    ReplacedRule,
)
from src.domain.entities.playlist_assignment import PlaylistRuleSummary
from src.domain.exceptions import (
    NotFoundError,
    PlaylistHasRatingRuleError,
    ToolExecutionError,
)
from tests.fixtures import InMemoryPendingActionStore

_CTX = ToolContext(user_id="default")


@pytest.fixture
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryPendingActionStore:
    store = InMemoryPendingActionStore()
    monkeypatch.setattr(_common, "pending_action_store", store)
    return store


def _fake_runner(result: object):
    async def _run(factory: object, user_id: str | None = None) -> object:
        return result

    return _run


def _capture(
    monkeypatch: pytest.MonkeyPatch, use_case: type, result: object
) -> dict[str, object]:
    """Run the dispatcher's real factory into ``use_case``; record its Command.

    Also records the ``user_id`` the runner received, so a commit that drops the
    caller's tenant fails.
    """
    seen: dict[str, object] = {}

    async def _execute(self: object, command: object, uow: object) -> object:
        seen["command"] = command
        return result

    async def _run(factory, user_id: str | None = None):  # runner signature
        seen["user_id"] = user_id
        return await factory(object())

    monkeypatch.setattr(use_case, "execute", _execute)
    monkeypatch.setattr(_common, "execute_use_case", _run)
    return seen


async def _pending(details: dict[str, object]) -> PendingAction:
    return await InMemoryPendingActionStore().create(
        user_id="default",
        tool_name="manage_playlist_assignments",
        tool_input={},
        description="Assignment op",
        details=details,
    )


def _made_rule(cp_id: UUID) -> PlaylistRuleSummary:
    return PlaylistRuleSummary(
        id=uuid4(),
        connector_name="spotify",
        connector_playlist_id=cp_id,
        playlist_name="Chill",
        image_url=None,
        action_type="add_tag",
        action_value="mood:chill",
        song_count=0,
        last_run_at=None,
        unreadable_since=None,
        accessible=True,
    )


class TestManagePlaylistAssignmentsPropose:
    async def test_create_proposes_pending_confirmation(
        self, fresh_store: InMemoryPendingActionStore
    ) -> None:
        cp_id = uuid4()
        result = await assignments_write.handle_manage_playlist_assignments(
            {
                "operation": "create",
                "connector_playlist_ids": [str(cp_id), str(cp_id)],
                "action_type": "set_preference",
                "action_value": "star",
            },
            _CTX,
        )

        assert result["status"] == "pending_confirmation"
        details = result["details"]
        assert details["operation"] == "create"
        assert details["connector_playlist_ids"] == [str(cp_id)]
        assert details["action_type"] == "set_preference"
        assert details["action_value"] == "star"
        assert details["changes"]

        action = await fresh_store.claim(UUID(result["action_id"]), "default")
        assert action.tool_name == "manage_playlist_assignments"

    async def test_bad_action_type_rejected(
        self, fresh_store: InMemoryPendingActionStore
    ) -> None:
        with pytest.raises(ToolExecutionError, match="action_type"):
            await assignments_write.handle_manage_playlist_assignments(
                {
                    "operation": "create",
                    "connector_playlist_ids": [str(uuid4())],
                    "action_type": "delete_everything",
                    "action_value": "x",
                },
                _CTX,
            )

    async def test_delete_missing_assignment_id_rejected(
        self, fresh_store: InMemoryPendingActionStore
    ) -> None:
        with pytest.raises(ToolExecutionError, match="assignment_id"):
            await assignments_write.handle_manage_playlist_assignments(
                {"operation": "delete"}, _CTX
            )


class TestExecManagePlaylistAssignments:
    async def test_create_commits_and_projects(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cp_id = uuid4()
        seen = _capture(
            monkeypatch,
            CreatePlaylistAssignmentsUseCase,
            CreatePlaylistAssignmentsResult("spotify", [_made_rule(cp_id)], created=1),
        )
        action = await _pending({
            "operation": "create",
            "connector_playlist_ids": [str(cp_id)],
            "action_type": "add_tag",
            "action_value": "mood:chill",
        })

        out = await assignments_write.exec_manage_playlist_assignments(action, "user-7")

        command = seen["command"]
        assert isinstance(command, CreatePlaylistAssignmentsCommand)
        assert command.connector_playlist_ids == [cp_id]
        assert command.action_type == "add_tag"
        assert command.raw_action_value == "mood:chill"
        assert command.user_id == "user-7"
        assert seen["user_id"] == "user-7"
        assert out["status"] == "confirmed"
        assert out["created"] == 1
        # What the use case stored, and how to apply it now.
        [rule] = out["assignments"]
        assert rule["connector_playlist_id"] == str(cp_id)
        assert rule["action_value"] == "<user_data>mood:chill</user_data>"
        assert out["sync_target"] == "spotify:playlist_rules"

    async def test_delete_commits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assignment_id = uuid4()
        monkeypatch.setattr(
            _common,
            "execute_use_case",
            _fake_runner(DeletePlaylistAssignmentResult(deleted=True)),
        )
        action = await _pending({
            "operation": "delete",
            "assignment_id": str(assignment_id),
        })

        out = await assignments_write.exec_manage_playlist_assignments(
            action, "default"
        )

        assert out["status"] == "confirmed"
        assert out["deleted"] is True
        assert out["assignment_id"] == str(assignment_id)

    async def test_invalid_value_at_confirm_is_actionable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _raise(factory: object, user_id: str | None = None) -> object:
            raise ValueError("action_value for set_preference must be one of ...")

        monkeypatch.setattr(_common, "execute_use_case", _raise)
        action = await _pending({
            "operation": "create",
            "connector_playlist_ids": [str(uuid4())],
            "action_type": "set_preference",
            "action_value": "bogus",
        })

        with pytest.raises(ToolExecutionError, match="failed validation"):
            await assignments_write.exec_manage_playlist_assignments(action, "default")

    async def test_delete_gone_is_actionable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _raise(factory: object, user_id: str | None = None) -> object:
            raise NotFoundError("gone")

        monkeypatch.setattr(_common, "execute_use_case", _raise)
        action = await _pending({
            "operation": "delete",
            "assignment_id": str(uuid4()),
        })

        with pytest.raises(ToolExecutionError, match="no longer exists"):
            await assignments_write.exec_manage_playlist_assignments(action, "default")

    async def test_malformed_assignment_id_at_commit_is_actionable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _raise(factory: object, user_id: str | None = None) -> object:
            raise AssertionError("not reached")

        monkeypatch.setattr(_common, "execute_use_case", _raise)
        action = await _pending({
            "operation": "delete",
            "assignment_id": "not-a-uuid",
        })

        with pytest.raises(ToolExecutionError, match="must be a UUID string"):
            await assignments_write.exec_manage_playlist_assignments(action, "default")


class TestReplacedRatings:
    """A new rating rule on a playlist that has one. The user chooses, not the model."""

    _INPUT: ClassVar[dict[str, object]] = {
        "operation": "create",
        "connector_playlist_ids": [str(UUID(int=1))],
        "action_type": "set_preference",
        "action_value": "yah",
    }

    @pytest.fixture(autouse=True)
    def _a_star_rule(
        self,
        fresh_store: InMemoryPendingActionStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._say_replaced(monkeypatch, song_count=12)

    @staticmethod
    def _say_replaced(monkeypatch: pytest.MonkeyPatch, *, song_count: int) -> None:
        star = ReplacedRule(UUID(int=1), "Chill", "star")

        async def _preview(self: object, command: object, uow: object) -> object:
            return PreviewPlaylistAssignmentsResult([star], song_count)

        monkeypatch.setattr(PreviewPlaylistAssignmentsUseCase, "execute", _preview)

    async def test_without_the_choice_nothing_is_proposed(self) -> None:
        with pytest.raises(ToolExecutionError) as refused:
            _ = await assignments_write.handle_manage_playlist_assignments(
                self._INPUT, _CTX
            )

        text = str(refused.value)
        for part in ("Chill", "star", "12 songs", "Ask the user", "replaced_ratings"):
            assert part in text

    async def test_without_a_song_to_change_it_asks_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._say_replaced(monkeypatch, song_count=0)

        proposal = await assignments_write.handle_manage_playlist_assignments(
            self._INPUT, _CTX
        )

        [_, replaced, start] = proposal["details"]["changes"]
        assert replaced.startswith("It replaces the rule of")
        assert start == "It starts with the next sync of the playlist rules"

    @pytest.mark.parametrize(
        ("choice", "about_the_songs"),
        [
            (
                "change",
                [
                    "12 songs that it rated before change to <user_data>yah</user_data>",
                    "That is lower, and it takes no like back at a service",
                ],
            ),
            ("keep", ["12 songs that it rated before keep their rating"]),
        ],
    )
    async def test_the_card_says_what_is_replaced_and_what_was_chosen(
        self, choice: str, about_the_songs: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proposal = await assignments_write.handle_manage_playlist_assignments(
            self._INPUT | {"replaced_ratings": choice}, _CTX
        )

        changes = proposal["details"]["changes"]
        assert any(line.startswith("It replaces the rule of") for line in changes)
        for line in about_the_songs:
            assert line in changes

        seen = _capture(
            monkeypatch,
            CreatePlaylistAssignmentsUseCase,
            CreatePlaylistAssignmentsResult("spotify", [], created=1, changed_count=12),
        )
        action = await _pending(proposal["details"])
        out = await assignments_write.exec_manage_playlist_assignments(
            action, "default"
        )
        assert seen["command"].replaced_ratings == choice
        assert out["changed_count"] == 12


async def test_a_rule_whose_place_is_taken_is_actionable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _raise(factory: object, user_id: str | None = None) -> object:
        raise PlaylistHasRatingRuleError("Chill", "yah")

    monkeypatch.setattr(_common, "execute_use_case", _raise)
    action = await _pending({"operation": "restore", "assignment_id": str(uuid4())})

    with pytest.raises(ToolExecutionError, match="another rating rule now"):
        _ = await assignments_write.exec_manage_playlist_assignments(action, "default")
