"""Unit tests for CreatePlaylistLinkUseCase."""

from unittest.mock import MagicMock
from uuid import uuid7

import pytest

from src.application.use_cases.create_playlist_link import (
    CreatePlaylistLinkCommand,
    CreatePlaylistLinkUseCase,
)
from src.domain.entities.playlist import Playlist
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection, SyncStatus
from src.domain.exceptions import NotFoundError, PlaylistNotEditableError
from tests.fixtures import (
    make_connector_playlist,
    make_mock_connector_provider,
    make_mock_uow_with_connector,
    make_playlist,
)

# Stable UUID for the default playlist used across tests
_DEFAULT_PLAYLIST_ID = uuid7()


def _make_uow_with_playlist(playlist: Playlist | None = None) -> MagicMock:
    """Create a mock UoW pre-configured with a playlist and connector."""
    playlist = playlist or make_playlist(id=_DEFAULT_PLAYLIST_ID, name="My Playlist")

    uow, mock_connector = make_mock_uow_with_connector(
        make_connector_playlist(
            connector_name="spotify",
            connector_playlist_identifier="ext123",
            name="External Playlist",
        )
    )
    # The connector owns identifier parsing; the stub strips a URL path the
    # way the real Spotify connector does.
    mock_connector.parse_playlist_identifier.side_effect = lambda raw: raw.rsplit(
        "/", 1
    )[-1]

    # Ownership gate: the playlist exists and belongs to the acting user
    uow.get_playlist_repository().is_owned_by.return_value = True

    # Link repo creates links
    def create_link(link: PlaylistLink, *, user_id: str) -> PlaylistLink:
        from attrs import evolve

        return evolve(link, id=uuid7())

    uow.get_playlist_link_repository().create_link.side_effect = create_link

    return uow


class TestCreatePlaylistLinkHappyPath:
    """Creating a new playlist link."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("direction", [SyncDirection.PUSH, SyncDirection.PULL])
    async def test_creates_link_with_requested_direction(self, direction):
        playlist = make_playlist(name="My Playlist")
        uow = _make_uow_with_playlist(playlist)

        result = await CreatePlaylistLinkUseCase().execute(
            CreatePlaylistLinkCommand(
                user_id="test-user",
                playlist_id=playlist.id,
                connector="spotify",
                connector_playlist_identifier="ext123",
                sync_direction=direction,
            ),
            uow,
        )

        assert result.link.playlist_id == playlist.id
        assert result.link.connector_name == "spotify"
        assert result.link.connector_playlist_identifier == "ext123"
        assert result.link.sync_direction == direction
        assert result.link.sync_status == SyncStatus.NEVER_SYNCED

    @pytest.mark.asyncio
    async def test_delegates_identifier_parsing_to_the_connector(self):
        playlist = make_playlist(name="My Playlist")
        uow = _make_uow_with_playlist(playlist)
        raw_input = "https://open.spotify.com/playlist/37i9dQZF1DZ06evO05tE88"

        result = await CreatePlaylistLinkUseCase().execute(
            CreatePlaylistLinkCommand(
                user_id="test-user",
                playlist_id=playlist.id,
                connector="spotify",
                connector_playlist_identifier=raw_input,
            ),
            uow,
        )

        mock_connector = uow.get_service_connector_provider().get_connector()
        mock_connector.parse_playlist_identifier.assert_called_once_with(raw_input)
        mock_connector.get_playlist.assert_called_once_with("37i9dQZF1DZ06evO05tE88")
        assert result.link.connector_playlist_identifier == "37i9dQZF1DZ06evO05tE88"

    @pytest.mark.asyncio
    async def test_caches_the_fetched_playlist_and_names_the_link_after_it(self):
        playlist = make_playlist(name="My Playlist")
        uow = _make_uow_with_playlist(playlist)
        fetched = uow.get_service_connector_provider().get_connector().get_playlist
        fetched.return_value = make_connector_playlist(
            connector_name="spotify",
            connector_playlist_identifier="ext123",
            name="Road Trip",
        )

        result = await CreatePlaylistLinkUseCase().execute(
            CreatePlaylistLinkCommand(
                user_id="test-user",
                playlist_id=playlist.id,
                connector="spotify",
                connector_playlist_identifier="ext123",
            ),
            uow,
        )

        uow.get_connector_playlist_repository().upsert_model.assert_awaited_once_with(
            fetched.return_value, user_id="test-user"
        )
        assert result.link.connector_playlist_name == "Road Trip"
        uow.commit.assert_awaited_once()


class TestCreatePlaylistLinkErrors:
    """Error cases for creating playlist links."""

    async def test_a_push_to_a_service_that_only_takes_songs_is_refused(self):
        """Before any request, so that no link exists that can't work."""
        uow = _make_uow_with_playlist()
        connector = uow.get_service_connector_provider().get_connector()
        uow.get_service_connector_provider().describe.return_value = (
            make_mock_connector_provider(
                name="newfm",
                capabilities=frozenset({"playlist_import", "playlist_export"}),
            ).describe()
        )

        with pytest.raises(PlaylistNotEditableError):
            await CreatePlaylistLinkUseCase().execute(
                CreatePlaylistLinkCommand(
                    user_id="test-user",
                    playlist_id=_DEFAULT_PLAYLIST_ID,
                    connector="newfm",
                    connector_playlist_identifier="ext123",
                    sync_direction=SyncDirection.PUSH,
                ),
                uow,
            )

        connector.get_playlist.assert_not_awaited()
        uow.get_playlist_link_repository().create_link.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_playlist_not_found_raises(self):
        uow = _make_uow_with_playlist()
        uow.get_playlist_repository().is_owned_by.return_value = False

        with pytest.raises(NotFoundError):
            await CreatePlaylistLinkUseCase().execute(
                CreatePlaylistLinkCommand(
                    user_id="test-user",
                    playlist_id=uuid7(),
                    connector="spotify",
                    connector_playlist_identifier="ext123",
                ),
                uow,
            )

    @pytest.mark.asyncio
    async def test_unknown_connector_raises(self):
        playlist = make_playlist(name="My Playlist")
        uow = _make_uow_with_playlist(playlist)
        uow.get_service_connector_provider().get_connector.side_effect = ValueError(
            "Unknown connector: badservice"
        )

        with pytest.raises(ValueError, match="Unknown connector"):
            await CreatePlaylistLinkUseCase().execute(
                CreatePlaylistLinkCommand(
                    user_id="test-user",
                    playlist_id=playlist.id,
                    connector="badservice",
                    connector_playlist_identifier="ext123",
                ),
                uow,
            )

    @pytest.mark.asyncio
    async def test_external_playlist_not_found_raises(self):
        playlist = make_playlist(name="My Playlist")
        uow = _make_uow_with_playlist(playlist)
        mock_connector = uow.get_service_connector_provider().get_connector()
        mock_connector.get_playlist.side_effect = ValueError(
            "Playlist not found on Spotify"
        )

        with pytest.raises(ValueError, match="Playlist not found"):
            await CreatePlaylistLinkUseCase().execute(
                CreatePlaylistLinkCommand(
                    user_id="test-user",
                    playlist_id=playlist.id,
                    connector="spotify",
                    connector_playlist_identifier="nonexistent",
                ),
                uow,
            )
