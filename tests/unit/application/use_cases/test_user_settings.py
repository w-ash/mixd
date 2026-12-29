"""Unit tests for the user-settings use cases.

Real persistence (default merging, upsert) is covered against a database in
``tests/integration/api/test_settings.py``. What matters here is the wiring:
that reads stay out of a write transaction, and that a patch commits.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.application.use_cases.user_settings import (
    GetUserSettingsCommand,
    GetUserSettingsUseCase,
    PatchUserSettingsCommand,
    PatchUserSettingsUseCase,
)
from tests.fixtures import make_mock_uow


def _uow_with_settings(*, load=None, patch=None):
    uow = make_mock_uow()
    repo = MagicMock()
    repo.load = AsyncMock(return_value=load or {})
    repo.patch = AsyncMock(return_value=patch or {})
    uow.get_user_settings_repository = MagicMock(return_value=repo)
    return uow, repo


_DEFAULTS = {"apple": "yah", "lastfm": "star", "spotify": "yah"}


class TestGetUserSettings:
    async def test_every_service_that_takes_likes_has_its_level(self) -> None:
        """What the user didn't choose, the connector says. A stray key is left out."""
        uow, repo = _uow_with_settings(
            load={
                "theme_mode": "light",
                "likes_from": {"spotify": "star", "napster": "yah"},
            }
        )

        result = await GetUserSettingsUseCase().execute(
            GetUserSettingsCommand(user_id="u1"), uow
        )

        assert result.settings == {
            "theme_mode": "light",
            "likes_from": _DEFAULTS | {"spotify": "star"},
        }
        repo.load.assert_awaited_once_with("u1")

    async def test_read_does_not_commit(self) -> None:
        """A GET holding open a write transaction would be a pointless lock."""
        uow, _ = _uow_with_settings(load={"theme_mode": "dark"})

        await GetUserSettingsUseCase().execute(
            GetUserSettingsCommand(user_id="u1"), uow
        )

        uow.commit.assert_not_awaited()


class TestPatchUserSettings:
    async def test_forwards_updates_and_commits(self) -> None:
        uow, repo = _uow_with_settings(patch={"theme_mode": "light"})

        result = await PatchUserSettingsUseCase().execute(
            PatchUserSettingsCommand(user_id="u1", updates={"theme_mode": "light"}), uow
        )

        assert result.settings == {"theme_mode": "light", "likes_from": _DEFAULTS}
        repo.patch.assert_awaited_once_with({"theme_mode": "light"}, "u1")
        uow.commit.assert_awaited_once()

    async def test_a_service_that_takes_no_likes_is_refused(self) -> None:
        uow, repo = _uow_with_settings()

        with pytest.raises(ValueError, match="no likes to napster"):
            await PatchUserSettingsUseCase().execute(
                PatchUserSettingsCommand("u1", {"likes_from": {"napster": "yah"}}), uow
            )

        repo.patch.assert_not_awaited()
