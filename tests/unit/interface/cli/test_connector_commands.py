"""Tests for CLI connector status command."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from src.domain.entities.connector import Connection, ConnectorStatus
from src.infrastructure.connectors.spotify.auth import SpotifyTokenManager
from src.interface.cli.app import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def forget_access():
    """The database write that withdraws the user's playlist access."""
    forget = AsyncMock()
    with (
        patch("src.interface.cli.connector_commands.forget_playlist_access", forget),
        patch("src.interface._shared.disconnect.forget_playlist_access", forget),
    ):
        yield forget


class TestConnectorsStatusCommand:
    def test_shows_each_service_with_its_state(self):
        statuses = [
            ConnectorStatus(
                "spotify",
                "oauth",
                Connection(state="usable", account_name="testuser", ends_at=1700000000),
            ),
            ConnectorStatus("tidal", "oauth", Connection(state="reconnect")),
            ConnectorStatus("discogs", "token", Connection(state="not_connected")),
            ConnectorStatus("musicbrainz", "none", Connection(state="not_connected")),
        ]

        with patch(
            "src.infrastructure.connectors._shared.connector_status.get_all_connector_statuses",
            new_callable=AsyncMock,
            return_value=statuses,
        ):
            result = runner.invoke(app, ["connectors"])

        assert result.exit_code == 0
        rows = {
            cells[1]: cells[2:5]
            for line in result.output.splitlines()
            if len(cells := [cell.strip() for cell in line.split("│")]) > 4
        }
        assert rows == {
            "spotify": ["Connected", "testuser", "2023-11-14"],
            "tidal": ["Reconnect needed", "—", "—"],
            "discogs": ["Disconnected", "—", "—"],
            "musicbrainz": ["No sign-in needed", "—", "—"],
        }


class TestDisconnectCommand:
    def test_browser_bridge_connector_can_disconnect(self):
        """Apple Music (browser_bridge) stores a credential — the guard must
        let it through, not reject it as credential-less."""
        storage = AsyncMock()
        with patch(
            "src.infrastructure.connectors._shared.token_storage.get_token_storage",
            return_value=storage,
        ):
            result = runner.invoke(app, ["connectors", "disconnect", "apple"])

        assert result.exit_code == 0
        assert "Disconnected apple" in result.output
        storage.delete_token.assert_awaited_once()
        assert storage.delete_token.await_args.args[0] == "apple"

    def test_device_code_connector_can_disconnect(self):
        """device_code stores a per-user credential (CREDENTIAL_AUTH_METHODS)
        — the next device-code connector must stay disconnectable without a
        gate edit."""
        storage = AsyncMock()
        registry = {"devbox": {"auth_method": "device_code"}}
        with (
            patch(
                "src.infrastructure.connectors.discovery.discover_connectors",
                return_value=registry,
            ),
            patch(
                "src.infrastructure.connectors._shared.token_storage.get_token_storage",
                return_value=storage,
            ),
        ):
            result = runner.invoke(app, ["connectors", "disconnect", "devbox"])

        assert result.exit_code == 0
        assert "Disconnected devbox" in result.output
        storage.delete_token.assert_awaited_once()
        assert storage.delete_token.await_args.args[0] == "devbox"

    def test_public_api_connector_cannot_disconnect(self):
        storage = AsyncMock()
        with patch(
            "src.infrastructure.connectors._shared.token_storage.get_token_storage",
            return_value=storage,
        ):
            result = runner.invoke(app, ["connectors", "disconnect", "musicbrainz"])

        assert result.exit_code != 0
        storage.delete_token.assert_not_awaited()
        assert "Traceback" not in result.output

    def test_disconnect_withdraws_playlist_access_and_states_what_is_kept(
        self, forget_access
    ):
        # v0.11.2 P S4: disconnect removes credentials, not data — the CLI
        # confirmation must say so, matching the web dialog's meaning.
        storage = AsyncMock()
        with patch(
            "src.infrastructure.connectors._shared.token_storage.get_token_storage",
            return_value=storage,
        ):
            result = runner.invoke(app, ["connectors", "disconnect", "spotify"])

        assert result.exit_code == 0
        normalized_output = " ".join(result.output.split())
        assert "likes, plays, playlists, and mappings" in normalized_output
        assert "reconnect" in normalized_output.lower()
        forget_access.assert_awaited_once_with("spotify", user_id="default")


class TestAuthSpotifyCommand:
    def test_stamps_account_id_into_extra_data_at_grant_time(self, forget_access):
        token_info = {
            "access_token": "access-tok",
            "refresh_token": "refresh-tok",
            "expires_at": 1_700_003_600,
            "scope": "user-library-read",
            "extra_data": {"authorized_at": 1_700_000_000},
        }
        storage = AsyncMock()

        with (
            patch.object(
                SpotifyTokenManager,
                "run_browser_auth",
                MagicMock(return_value="auth-code"),
            ),
            patch.object(
                SpotifyTokenManager,
                "exchange_code",
                AsyncMock(return_value=token_info),
            ),
            patch(
                "src.infrastructure.connectors._shared.token_storage.get_token_storage",
                return_value=storage,
            ),
            patch(
                "src.infrastructure.connectors.spotify.status.fetch_spotify_profile",
                AsyncMock(return_value=("Real Name", "acct-cli-123")),
            ),
            patch(
                "src.interface.cli.connector_commands.sync_play_polling_after_auth",
                AsyncMock(),
            ),
        ):
            result = runner.invoke(app, ["connectors", "auth", "spotify"])

        assert result.exit_code == 0
        storage.save_token.assert_awaited_once()
        service, _user_id, saved = storage.save_token.await_args.args
        assert service == "spotify"
        assert saved["account_name"] == "Real Name"
        assert saved["extra_data"]["account_id"] == "acct-cli-123"
        # authorized_at (stamped by exchange_code) survives the account_id merge.
        assert saved["extra_data"]["authorized_at"] == 1_700_000_000
        # The new account must not see the old one's playlists.
        forget_access.assert_awaited_once_with("spotify", user_id="default")
