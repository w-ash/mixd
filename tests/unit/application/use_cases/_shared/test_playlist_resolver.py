"""Tests for the shared playlist resolution helpers.

Validates that ``resolve_playlist`` works for mixd's ids, for a named service's
ids and for neither, and that ``require_owned_playlist`` gates on the
ownership predicate rather than hydrating the row.
"""

from uuid import uuid7

import pytest

from src.application.use_cases._shared.playlist_resolver import (
    require_owned_playlist,
    require_playlist,
    resolve_playlist,
)
from src.domain.exceptions import NotFoundError
from tests.fixtures import make_playlist
from tests.fixtures.mocks import make_mock_uow


@pytest.fixture
def mock_uow():
    """Mock UnitOfWork with playlist repository."""
    return make_mock_uow()


class TestResolvePlaylist:
    """Test resolve_playlist with various ID types and options."""

    async def test_uuid_id_found(self, mock_uow):
        """UUID playlist_id resolves via get_playlist_by_id."""
        playlist = make_playlist(name="Found")
        mock_uow.get_playlist_repository().get_playlist_by_id.return_value = playlist

        result = await resolve_playlist(str(playlist.id), mock_uow, user_id="test-user")

        assert result is playlist
        mock_uow.get_playlist_repository().get_playlist_by_id.assert_awaited_once_with(
            playlist.id, user_id="test-user"
        )

    async def test_an_id_that_mixd_doesnt_have_finds_nothing(self, mock_uow):
        mock_uow.get_playlist_repository().get_playlist_by_id.side_effect = (
            NotFoundError("not found")
        )

        for playlist_id in (str(uuid7()), "not-a-uuid"):
            assert (
                await resolve_playlist(playlist_id, mock_uow, user_id="test-user")
                is None
            )
            with pytest.raises(NotFoundError, match=playlist_id):
                await require_playlist(playlist_id, mock_uow, user_id="test-user")

        mock_uow.get_playlist_repository().get_playlist_by_connector.assert_not_awaited()

    async def test_a_named_service_finds_the_playlist_linked_to_its_id(self, mock_uow):
        """The id can look like one of mixd's own."""
        playlist = make_playlist(name="Linked")
        repo = mock_uow.get_playlist_repository()
        repo.get_playlist_by_connector.return_value = playlist
        identifier = str(uuid7())

        result = await resolve_playlist(
            identifier, mock_uow, user_id="test-user", connector="tidal"
        )

        assert result is playlist
        repo.get_playlist_by_connector.assert_awaited_once_with(
            "tidal", identifier, user_id="test-user", raise_if_not_found=False
        )
        repo.get_playlist_by_id.assert_not_awaited()


class TestRequireOwnedPlaylist:
    """The ownership gate is a predicate — it never loads the playlist."""

    async def test_owned_playlist_passes_without_loading_the_row(self, mock_uow):
        playlist_id = uuid7()
        mock_uow.get_playlist_repository().is_owned_by.return_value = True

        await require_owned_playlist(playlist_id, mock_uow, user_id="test-user")

        mock_uow.get_playlist_repository().is_owned_by.assert_awaited_once_with(
            playlist_id, user_id="test-user"
        )
        mock_uow.get_playlist_repository().get_playlist_by_id.assert_not_awaited()

    async def test_unowned_or_missing_playlist_raises_not_found(self, mock_uow):
        playlist_id = uuid7()
        mock_uow.get_playlist_repository().is_owned_by.return_value = False

        with pytest.raises(NotFoundError, match=str(playlist_id)):
            await require_owned_playlist(playlist_id, mock_uow, user_id="test-user")
