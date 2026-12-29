"""Registry-declared links out to a connector's own web pages.

Each connector declares ``track_url``, ``artist_url``, ``album_url`` and
``playlist_url`` in its config; this module is the single reader, so no surface
grows a URL switch of its own.

An unknown service, or a connector with no hook for that entity, yields None
rather than a guessed URL.
"""

from collections.abc import Mapping

from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.shared import JsonValue
from src.infrastructure.connectors.protocols import ConnectorConfig


def _config_for(service: str) -> ConnectorConfig | None:
    """Registry entry named ``service``."""
    from src.infrastructure.connectors.discovery import discover_connectors

    return discover_connectors().get(service)


def connector_track_url(service: str, connector_track_id: str) -> str | None:
    """Public page for a connector track, or None when the connector has none.

    A ``*`` in it stands for the country of the user's account.
    """
    config = _config_for(service)
    hook = config.get("track_url") if config else None
    return hook(connector_track_id) if hook else None


def connector_playlist_url(
    service: str, identifier: str, raw_metadata: Mapping[str, JsonValue]
) -> str | None:
    """Address that opens a playlist, or None when it has none.

    A ``*`` in it stands for the country of the user's account.
    """
    config = _config_for(service)
    hook = config.get("playlist_url") if config else None
    return hook(identifier, raw_metadata) if hook else None


def connector_artist_url(service: str, connector_artist_id: str) -> str | None:
    """Public page for a connector artist, or None when the connector has none.

    A blank identifier yields None too: there is no page to link.
    """
    if not connector_artist_id.strip():
        return None
    config = _config_for(service)
    hook = config.get("artist_url") if config else None
    return hook(connector_artist_id) if hook else None


def connector_artist_address(service: str, connector_artist_id: str) -> str | None:
    """Where MusicBrainz lists a service's artist, or None when it lists none there."""
    config = _config_for(service)
    artist_address = config.get("artist_address") if config else None
    return artist_address(connector_artist_id) if artist_address else None


def connector_album_url(album: ConnectorAlbum) -> str | None:
    """Public page for a service's album record, or None when the service has none."""
    config = _config_for(album.connector_name)
    hook = config.get("album_url") if config else None
    return hook(album) if hook else None
