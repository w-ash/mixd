"""Disconnecting a service, for the web and the CLI."""

from src.application.services.connector_playlist_sync_service import (
    forget_playlist_access,
)
from src.application.services.play_poll_policy import (
    stop_play_polling_after_disconnect,
)
from src.domain.entities.connector import CREDENTIAL_AUTH_METHODS


async def disconnect(service: str, user_id: str) -> None:
    """Forget a user's sign-in to a service, and stop what polls with it.

    Imported likes, plays, playlists and mappings are the user's records and stay.

    Raises:
        ValueError: The service is unknown, or has no sign-in to forget.
    """
    from src.infrastructure.connectors._shared.token_storage import get_token_storage
    from src.infrastructure.connectors.discovery import discover_connectors

    config = discover_connectors().get(service)
    if config is None:
        raise ValueError(f"Unknown connector: {service}")
    if config["auth_method"] not in CREDENTIAL_AUTH_METHODS:
        raise ValueError(f"{service} does not store credentials to disconnect")
    await forget_playlist_access(service, user_id=user_id)
    await get_token_storage().delete_token(service, user_id)
    if config.get("supports_play_polling", False):
        # Without this the poller keeps firing against a sign-in that no longer
        # exists — harmless (every tick vetoes) but it clutters the run log.
        await stop_play_polling_after_disconnect(user_id)
