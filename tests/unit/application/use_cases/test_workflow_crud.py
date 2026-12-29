"""Unit tests for workflow CRUD use cases.

Tests list, get, create, update, and delete operations using mock UoW.
Also verifies that UpdateWorkflowUseCase creates version records.
"""

from unittest.mock import AsyncMock
from uuid import uuid7

import pytest

from src.application.use_cases.workflow_crud import (
    CreateWorkflowCommand,
    CreateWorkflowUseCase,
    DeleteWorkflowCommand,
    DeleteWorkflowUseCase,
    DuplicateWorkflowCommand,
    DuplicateWorkflowUseCase,
    GetWorkflowCommand,
    GetWorkflowUseCase,
    InstantiateWorkflowCommand,
    InstantiateWorkflowUseCase,
    ListWorkflowsCommand,
    ListWorkflowsUseCase,
    UpdateWorkflowCommand,
    UpdateWorkflowUseCase,
    generate_change_summary,
)
from src.domain.entities.workflow import WorkflowTaskDef
from src.domain.exceptions import NotFoundError
from tests.fixtures import (
    make_mock_uow,
    make_mock_workflow_repo,
    make_workflow,
    make_workflow_def,
)


class TestListWorkflows:
    async def test_returns_all_workflows(self) -> None:
        workflows = [make_workflow(), make_workflow()]
        repo = make_mock_workflow_repo(list_workflows=workflows)
        uow = make_mock_uow(workflow_repo=repo)

        result = await ListWorkflowsUseCase().execute(
            ListWorkflowsCommand(user_id="test-user"), uow
        )

        assert result.total_count == 2
        assert result.workflows == workflows


class TestGetWorkflow:
    async def test_returns_workflow(self) -> None:
        workflow = make_workflow()
        repo = make_mock_workflow_repo(get_workflow_by_id=workflow)
        uow = make_mock_uow(workflow_repo=repo)

        result = await GetWorkflowUseCase().execute(
            GetWorkflowCommand(user_id="test-user", workflow_id=workflow.id), uow
        )

        assert result.workflow.id == workflow.id

    async def test_not_found_propagates(self) -> None:
        repo = make_mock_workflow_repo()
        repo.get_workflow_by_id.side_effect = NotFoundError("nope")
        uow = make_mock_uow(workflow_repo=repo)

        with pytest.raises(NotFoundError):
            await GetWorkflowUseCase().execute(
                GetWorkflowCommand(user_id="test-user", workflow_id=uuid7()), uow
            )


class TestCreateWorkflow:
    async def test_creates_workflow(self) -> None:
        wf_def = make_workflow_def()
        repo = make_mock_workflow_repo()
        uow = make_mock_uow(workflow_repo=repo)

        result = await CreateWorkflowUseCase().execute(
            CreateWorkflowCommand(user_id="test-user", definition=wf_def), uow
        )

        saved = repo.save_workflow.call_args[0][0]
        assert saved.user_id == "test-user"
        assert saved.definition == wf_def
        assert result.workflow is saved

    async def test_validation_failure_raises(self) -> None:
        from src.domain.entities.workflow import WorkflowDef

        empty_def = WorkflowDef(id="empty", name="Empty", tasks=[])
        uow = make_mock_uow()

        with pytest.raises(ValueError, match="no tasks"):
            await CreateWorkflowUseCase().execute(
                CreateWorkflowCommand(user_id="test-user", definition=empty_def), uow
            )


class TestInstantiateWorkflow:
    async def test_instantiates_user_owned_workflow(self) -> None:
        wf_def = make_workflow_def(name="Discovery Mix")
        repo = make_mock_workflow_repo()
        uow = make_mock_uow(workflow_repo=repo)

        result = await InstantiateWorkflowUseCase().execute(
            InstantiateWorkflowCommand(user_id="test-user", definition=wf_def), uow
        )

        repo.save_workflow.assert_called_once()
        saved = repo.save_workflow.call_args[0][0]
        assert saved.user_id == "test-user"
        assert saved.definition.name == wf_def.name
        # Pipeline is copied verbatim; only the slug is regenerated.
        assert saved.definition.tasks == wf_def.tasks
        assert result.workflow.user_id == "test-user"

    async def test_regenerates_unique_slug(self) -> None:
        """The slug is freshly minted so two instantiations never collide."""
        wf_def = make_workflow_def(id="hidden_gems", name="Hidden Gems")
        repo = make_mock_workflow_repo()
        uow = make_mock_uow(workflow_repo=repo)

        await InstantiateWorkflowUseCase().execute(
            InstantiateWorkflowCommand(user_id="u", definition=wf_def), uow
        )
        first = repo.save_workflow.call_args[0][0].definition.id

        await InstantiateWorkflowUseCase().execute(
            InstantiateWorkflowCommand(user_id="u", definition=wf_def), uow
        )
        second = repo.save_workflow.call_args[0][0].definition.id

        assert first != wf_def.id  # source slug is not reused
        assert first != second  # each instantiation is unique
        assert first.startswith("hidden-gems-")  # derived from the name, readable

    async def test_validation_failure_raises(self) -> None:
        from src.domain.entities.workflow import WorkflowDef

        empty_def = WorkflowDef(id="empty", name="Empty", tasks=[])
        uow = make_mock_uow()

        with pytest.raises(ValueError, match="no tasks"):
            await InstantiateWorkflowUseCase().execute(
                InstantiateWorkflowCommand(user_id="test-user", definition=empty_def),
                uow,
            )

    async def test_the_new_playlist_goes_to_the_chosen_service(self) -> None:
        """A step that writes to a playlist of its own keeps its service."""
        wf_def = make_workflow_def(
            tasks=[
                WorkflowTaskDef(id="src", type="source.played_tracks"),
                WorkflowTaskDef(
                    id="new",
                    type="destination.create_playlist",
                    config={"name": "Mix"},
                    upstream=["src"],
                ),
                WorkflowTaskDef(
                    id="old",
                    type="destination.update_playlist",
                    config={"playlist_id": "p1", "connector": "spotify"},
                    upstream=["src"],
                ),
            ]
        )

        result = await InstantiateWorkflowUseCase().execute(
            InstantiateWorkflowCommand(
                user_id="u", definition=wf_def, connector="spotify"
            ),
            make_mock_uow(workflow_repo=make_mock_workflow_repo()),
        )

        assert [task.config for task in result.workflow.definition.tasks] == [
            {},
            {"name": "Mix", "connector": "spotify"},
            {"playlist_id": "p1", "connector": "spotify"},
        ]

    async def test_a_service_without_playlists_is_refused(self) -> None:
        with pytest.raises(ValueError, match="can't create a playlist on 'lastfm'"):
            await InstantiateWorkflowUseCase().execute(
                InstantiateWorkflowCommand(
                    user_id="u", definition=make_workflow_def(), connector="lastfm"
                ),
                make_mock_uow(),
            )


class TestDuplicateWorkflow:
    async def test_duplicates_into_independent_copy(self) -> None:
        existing = make_workflow(definition=make_workflow_def(name="My Mix"))
        repo = make_mock_workflow_repo(get_workflow_by_id=existing)
        uow = make_mock_uow(workflow_repo=repo)

        result = await DuplicateWorkflowUseCase().execute(
            DuplicateWorkflowCommand(user_id="test-user", workflow_id=existing.id), uow
        )

        repo.save_workflow.assert_called_once()
        saved = repo.save_workflow.call_args[0][0]
        assert saved.user_id == "test-user"
        assert saved.definition.name == "My Mix (copy)"
        # A fresh slug — never the source's — so CLI/seeder slug lookups stay unambiguous.
        assert saved.definition.id != existing.definition.id
        assert saved.definition.tasks == existing.definition.tasks
        assert result.workflow.user_id == "test-user"

    async def test_missing_workflow_propagates_not_found(self) -> None:
        repo = make_mock_workflow_repo()
        repo.get_workflow_by_id.side_effect = NotFoundError("nope")
        uow = make_mock_uow(workflow_repo=repo)

        with pytest.raises(NotFoundError):
            await DuplicateWorkflowUseCase().execute(
                DuplicateWorkflowCommand(user_id="u", workflow_id=uuid7()), uow
            )


class TestUpdateWorkflow:
    async def test_saves_the_new_definition_on_the_existing_workflow(self) -> None:
        existing = make_workflow()
        new_def = make_workflow_def(name="Updated")
        repo = make_mock_workflow_repo(get_workflow_by_id=existing)
        uow = make_mock_uow(workflow_repo=repo)

        result = await UpdateWorkflowUseCase().execute(
            UpdateWorkflowCommand(
                user_id="test-user", workflow_id=existing.id, definition=new_def
            ),
            uow,
        )

        saved = repo.save_workflow.call_args[0][0]
        assert saved.id == existing.id
        assert saved.definition == new_def
        assert result.workflow is saved
        repo.get_workflow_by_id.assert_awaited_once_with(
            existing.id, user_id="test-user"
        )

    async def test_name_only_change_keeps_version_and_takes_no_snapshot(self) -> None:
        """definition_version stays the same when only name/description changes."""
        existing = make_workflow(definition_version=5)
        # Same tasks, different name
        new_def = make_workflow_def(name="New Name", tasks=existing.definition.tasks)
        repo = make_mock_workflow_repo(get_workflow_by_id=existing)
        version_repo = AsyncMock()
        uow = make_mock_uow(workflow_repo=repo, workflow_version_repo=version_repo)

        await UpdateWorkflowUseCase().execute(
            UpdateWorkflowCommand(
                user_id="test-user", workflow_id=existing.id, definition=new_def
            ),
            uow,
        )

        saved = repo.save_workflow.call_args[0][0]
        assert saved.definition_version == 5
        assert saved.definition.name == "New Name"
        version_repo.create_version.assert_not_called()

    async def test_not_found_propagates(self) -> None:
        repo = make_mock_workflow_repo()
        repo.get_workflow_by_id.side_effect = NotFoundError("nope")
        uow = make_mock_uow(workflow_repo=repo)

        with pytest.raises(NotFoundError):
            await UpdateWorkflowUseCase().execute(
                UpdateWorkflowCommand(
                    user_id="test-user",
                    workflow_id=uuid7(),
                    definition=make_workflow_def(),
                ),
                uow,
            )

    async def test_task_change_snapshots_prior_definition_and_bumps_version(
        self,
    ) -> None:
        """When tasks change, the prior definition is snapshotted and the version bumps."""
        from src.domain.entities.workflow import WorkflowTaskDef

        existing = make_workflow(definition_version=3)
        new_tasks = [
            WorkflowTaskDef(
                id="source", type="source.played_tracks", config={"service": "spotify"}
            ),
            WorkflowTaskDef(
                id="filter",
                type="filter.by_metric",
                config={"metric_name": "play_count", "min_value": 1},
                upstream=["source"],
            ),
        ]
        new_def = make_workflow_def(tasks=new_tasks)
        repo = make_mock_workflow_repo(get_workflow_by_id=existing)
        version_repo = AsyncMock()
        version_repo.get_max_version_number.return_value = 0
        version_repo.create_version.side_effect = lambda v: v
        uow = make_mock_uow(workflow_repo=repo, workflow_version_repo=version_repo)

        await UpdateWorkflowUseCase().execute(
            UpdateWorkflowCommand(
                user_id="test-user", workflow_id=existing.id, definition=new_def
            ),
            uow,
        )

        version_repo.create_version.assert_called_once()
        snapshot = version_repo.create_version.call_args[0][0]
        assert snapshot.version == 1
        assert snapshot.workflow_id == existing.id
        assert snapshot.definition == existing.definition
        assert repo.save_workflow.call_args[0][0].definition_version == 4


class TestGenerateChangeSummary:
    def test_added_nodes(self) -> None:
        from src.domain.entities.workflow import WorkflowTaskDef

        old = make_workflow_def()
        new_tasks = [
            *old.tasks,
            WorkflowTaskDef(
                id="filter",
                type="filter.by_metric",
                config={"metric_name": "play_count"},
                upstream=["source"],
            ),
        ]
        new = make_workflow_def(tasks=new_tasks)
        assert "Added 1 node" in generate_change_summary(old, new)

    def test_removed_nodes(self) -> None:
        from src.domain.entities.workflow import WorkflowTaskDef

        old_tasks = [
            WorkflowTaskDef(
                id="a", type="source.played_tracks", config={"service": "spotify"}
            ),
            WorkflowTaskDef(
                id="b",
                type="filter.by_metric",
                config={"metric_name": "play_count"},
                upstream=["a"],
            ),
        ]
        old = make_workflow_def(tasks=old_tasks)
        new = make_workflow_def(tasks=[old_tasks[0]])
        assert "Removed 1 node" in generate_change_summary(old, new)


class TestDeleteWorkflow:
    async def test_deletes_workflow(self) -> None:
        existing = make_workflow()
        repo = make_mock_workflow_repo(get_workflow_by_id=existing)
        uow = make_mock_uow(workflow_repo=repo)

        result = await DeleteWorkflowUseCase().execute(
            DeleteWorkflowCommand(user_id="test-user", workflow_id=existing.id), uow
        )

        repo.delete_workflow.assert_called_once_with(existing.id, user_id="test-user")
        assert result.workflow_id == existing.id

    async def test_not_found_propagates(self) -> None:
        repo = make_mock_workflow_repo(delete_workflow=False)
        uow = make_mock_uow(workflow_repo=repo)

        with pytest.raises(NotFoundError):
            await DeleteWorkflowUseCase().execute(
                DeleteWorkflowCommand(user_id="test-user", workflow_id=uuid7()), uow
            )
