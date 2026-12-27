"""Shared connector resolution logic for use cases.

Resolves a connector instance from the UoW's service connector provider,
gated on the capability the registry declares for it. The typed wrappers
below are the surface use cases call; each names one port, so a caller gets a
narrowed type and a registry-backed guarantee that the service actually offers
the operation.
"""

from src.application.connector_protocols import (
    AlbumPayloadConnector,
    DiscogsCollectionConnector,
    LikesReader,
    LikesWriter,
    PlaylistEditor,
    PlaylistReader,
    PlaylistWriter,
    TidalFavoritesConnector,
    TrackConversionConnector,
    TrackPayloadConnector,
    resolve_connector_capability,
)
from src.domain.exceptions import PlaylistNotEditableError
from src.domain.repositories.uow import UnitOfWorkProtocol


def resolve_capability[ConnectorT](
    service: str, uow: UnitOfWorkProtocol, port: type[ConnectorT]
) -> ConnectorT:
    """Resolve a connector from the UoW provider, gated on the port's capability.

    Thin binding of ``resolve_connector_capability`` to the UoW's service
    connector provider; the gate, its exception types, and its messages live
    there.

    Raises:
        ValueError: If the service is unregistered or lacks the capability.
        TypeError: If the connector does not implement ``port``.
    """
    return resolve_connector_capability(
        uow.get_service_connector_provider(), service, port
    )


def resolve_playlist_reader(service: str, uow: UnitOfWorkProtocol) -> PlaylistReader:
    """Resolve a connector typed for listing and reading playlists."""
    return resolve_capability(service, uow, PlaylistReader)


def resolve_playlist_writer(service: str, uow: UnitOfWorkProtocol) -> PlaylistWriter:
    """Resolve a connector typed for creating playlists and adding songs."""
    return resolve_capability(service, uow, PlaylistWriter)


def resolve_playlist_editor(service: str, uow: UnitOfWorkProtocol) -> PlaylistEditor:
    """Resolve a connector typed for changing playlists.

    The gate of everything that would make a playlist equal to another: a push, a
    replacement, a new name. Ask before the first request.

    Raises:
        PlaylistNotEditableError: If the service has no such calls.
    """
    descriptor = uow.get_service_connector_provider().describe(service)
    if "playlist_sync" not in descriptor.capabilities:
        raise PlaylistNotEditableError(descriptor.display_name)
    return resolve_capability(service, uow, PlaylistEditor)


def resolve_likes_reader(service: str, uow: UnitOfWorkProtocol) -> LikesReader:
    """Resolve a connector typed for reading the user's likes."""
    return resolve_capability(service, uow, LikesReader)


def resolve_likes_writer(service: str, uow: UnitOfWorkProtocol) -> LikesWriter:
    """Resolve a connector typed for adding likes."""
    return resolve_capability(service, uow, LikesWriter)


def resolve_discogs_collection_connector(
    uow: UnitOfWorkProtocol,
) -> DiscogsCollectionConnector:
    """Resolve the Discogs connector typed for raw collection reads.

    Fixed service name: the raw collection seam has no capability of its own
    (no domain entities exist for Discogs releases yet), so there is nothing
    for another connector to declare.
    """
    connector = uow.get_service_connector_provider().get_connector("discogs")
    if not isinstance(connector, DiscogsCollectionConnector):
        raise TypeError("Connector 'discogs' does not support collection reads")
    return connector


def resolve_tidal_favorites_connector(
    uow: UnitOfWorkProtocol,
) -> TidalFavoritesConnector:
    """Resolve the Tidal connector typed for raw favorites reads.

    Fixed service name for the same reason as the Discogs collection seam.
    """
    connector = uow.get_service_connector_provider().get_connector("tidal")
    if not isinstance(connector, TidalFavoritesConnector):
        raise TypeError("Connector 'tidal' does not support favorites reads")
    return connector


def resolve_album_payload_connector(
    service: str, uow: UnitOfWorkProtocol
) -> AlbumPayloadConnector:
    """Resolve a connector typed for full album reads.

    No registry capability covers this: it serves album enrichment and is
    not an operation a user picks, so the protocol check stands alone.

    Raises:
        TypeError: If the connector doesn't read full albums.
    """
    connector = uow.get_service_connector_provider().get_connector(service)
    if not isinstance(connector, AlbumPayloadConnector):
        raise TypeError(f"Connector '{service}' does not read full albums")
    return connector


def resolve_track_payload_connector(
    service: str, uow: UnitOfWorkProtocol
) -> TrackPayloadConnector:
    """Resolve a connector typed for track reads by id.

    No registry capability covers this: it completes stored songs and is not
    an operation a user picks, so the protocol check stands alone.

    Raises:
        TypeError: If the connector doesn't read tracks by id.
    """
    connector = uow.get_service_connector_provider().get_connector(service)
    if not isinstance(connector, TrackPayloadConnector):
        raise TypeError(f"Connector '{service}' does not read tracks by id")
    return connector


def resolve_track_conversion_connector(
    service: str, uow: UnitOfWorkProtocol
) -> TrackConversionConnector:
    """Resolve a connector typed for track data conversion.

    Used when converting raw track data dicts (e.g., from playlist extras)
    into ConnectorTrack domain entities. No registry capability covers this —
    it is an internal decoding detail of the adapter, not a user-facing
    operation — so the protocol check stands alone.

    Raises:
        TypeError: If the connector doesn't support track conversion.
    """
    connector = uow.get_service_connector_provider().get_connector(service)
    if not isinstance(connector, TrackConversionConnector):
        raise TypeError(f"Connector '{service}' does not support track conversion")
    return connector
