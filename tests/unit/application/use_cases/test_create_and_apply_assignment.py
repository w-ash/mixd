"""Unit tests for CreateAndApplyAssignmentUseCase — create + apply composition."""

from unittest.mock import AsyncMock, patch
from uuid import uuid7

import pytest

from src.application.services.connector_playlist_sync_service import RefreshFailure
from src.application.use_cases.apply_playlist_assignments import (
    ApplyPlaylistAssignmentsResult,
    ApplyPlaylistAssignmentsUseCase,
)
from src.application.use_cases.create_and_apply_assignment import (
    CreateAndApplyAssignmentCommand,
    CreateAndApplyAssignmentUseCase,
)
from src.application.use_cases.create_playlist_assignment import (
    CreatePlaylistAssignmentResult,
    CreatePlaylistAssignmentUseCase,
)
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import (
    PlaylistAccessRefusedError,
    PlaylistTracksUnavailableError,
    ServiceUnavailableError,
)
from tests.fixtures import make_mock_uow


class TestCreateAndApplyAssignment:
    async def test_creates_then_applies_new_assignment(self):
        uow = make_mock_uow()
        cp_id = uuid7()
        assignment = PlaylistAssignment.create(
            user_id="u",
            connector_playlist_id=cp_id,
            action_type="add_tag",
            raw_action_value="mood:chill",
        )
        apply_result = ApplyPlaylistAssignmentsResult(0, 0, 1, 0, 0, 1)

        with (
            patch.object(
                CreatePlaylistAssignmentUseCase,
                "execute",
                AsyncMock(
                    return_value=CreatePlaylistAssignmentResult(
                        assignment=assignment, created=True
                    )
                ),
            ),
            patch.object(
                ApplyPlaylistAssignmentsUseCase,
                "execute",
                AsyncMock(return_value=apply_result),
            ) as apply_exec,
        ):
            result = await CreateAndApplyAssignmentUseCase().execute(
                CreateAndApplyAssignmentCommand(
                    user_id="u",
                    connector_playlist_id=cp_id,
                    action_type="add_tag",
                    raw_action_value="mood:chill",
                ),
                uow,
            )

        assert result.assignment is assignment
        assert result.apply_result is apply_result
        # The apply leg is scoped to exactly the created assignment's id.
        apply_cmd = apply_exec.await_args.args[0]
        assert apply_cmd.assignment_ids == [assignment.id]

    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (
                PlaylistAccessRefusedError("spotify", "sp1"),
                "The assignment is saved but not applied. spotify playlist sp1",
            ),
            (
                PlaylistTracksUnavailableError("spotify", "Mix"),
                "The assignment is saved but not applied. spotify does not show",
            ),
            (
                ServiceUnavailableError("Spotify did not answer."),
                "The assignment is saved but not applied. Spotify did not answer.",
            ),
        ],
        ids=["refused", "withheld", "outage"],
    )
    async def test_a_skip_is_an_error_and_not_an_empty_success(
        self, error: Exception, message: str
    ):
        """The answer has only counts, so a skip would look like no matches."""
        assignment = PlaylistAssignment.create(
            user_id="u",
            connector_playlist_id=uuid7(),
            action_type="add_tag",
            raw_action_value="mood:chill",
        )
        skipped = RefreshFailure(
            connector_playlist_identifier=ConnectorPlaylistIdentifier("sp1"),
            error=error,
        )

        with (
            patch.object(
                CreatePlaylistAssignmentUseCase,
                "execute",
                AsyncMock(
                    return_value=CreatePlaylistAssignmentResult(
                        assignment=assignment, created=True
                    )
                ),
            ),
            patch.object(
                ApplyPlaylistAssignmentsUseCase,
                "execute",
                AsyncMock(
                    return_value=ApplyPlaylistAssignmentsResult(
                        0, 0, 0, 0, 0, 0, skipped=[skipped]
                    )
                ),
            ),
            pytest.raises(type(error), match=message),
        ):
            await CreateAndApplyAssignmentUseCase().execute(
                CreateAndApplyAssignmentCommand(
                    user_id="u",
                    connector_playlist_id=assignment.connector_playlist_id,
                    action_type="add_tag",
                    raw_action_value="mood:chill",
                ),
                make_mock_uow(),
            )
