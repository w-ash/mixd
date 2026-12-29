"""The connector-registry access contract, shared across the application layer.

A leaf protocol (no workflow or infrastructure dependencies) so any use case or
service can read the static connector registry — display names, categories,
auth methods, capabilities, external page links — and build connector clients,
without importing infrastructure. The per-user runtime half
(``ConnectorStatus``) stays with the status probes; this is the declarative
half only.
"""

from collections.abc import Mapping
from operator import attrgetter
from typing import Protocol

from src.domain.entities.album import ConnectorAlbum
from src.domain.entities.connector import Capability, ConnectorDescriptor
from src.domain.entities.shared import JsonValue


class ConnectorCatalog(Protocol):
    """Abstracts connector registry access so application never imports infrastructure."""

    def list_descriptors(self) -> list[ConnectorDescriptor]:
        """Return a descriptor for every registered connector."""
        ...

    def describe(self, name: str) -> ConnectorDescriptor:
        """Return one connector's descriptor.

        Raises:
            ValueError: If the connector is not registered.
        """
        ...

    def create_connector(self, name: str, *, user_id: str) -> object:
        """Build a new client instance for one connector, bound to one user.

        A client reads its user from the ambient context once, when it is
        built, so the caller names the user here.

        Returns ``object``: callers narrow via the capability protocols in
        ``application/connector_protocols.py``.

        Raises:
            ValueError: If the connector is not registered.
        """
        ...

    def artist_url(self, name: str, artist_id: str) -> str | None:
        """Return the connector's own web page for one of its artists.

        None when the connector is unregistered, declares no artist link, or
        the identifier is blank — the detail page renders the mapping without
        a link rather than a guessed URL.
        """
        ...

    def album_url(self, album: ConnectorAlbum) -> str | None:
        """Return the service's own web page for one of its album records.

        None when the connector is unregistered or declares no album link.
        """
        ...

    def track_url(self, name: str, track_id: str) -> str | None:
        """Return the connector's own web page for one of its songs.

        None when the connector is unregistered or declares no song link.
        """
        ...

    def playlist_url(
        self, name: str, identifier: str, raw_metadata: Mapping[str, JsonValue]
    ) -> str | None:
        """Return the address that opens a playlist, for others too.

        None when the connector is unregistered or the playlist has no address.
        """
        ...


class _DiscoveryConnectorCatalog:
    """Catalog backed by infrastructure connector discovery."""

    def list_descriptors(self) -> list[ConnectorDescriptor]:
        from src.infrastructure.connectors import (
            describe_connector,
            discover_connectors,
        )

        return [describe_connector(name) for name in discover_connectors()]

    def describe(self, name: str) -> ConnectorDescriptor:
        from src.infrastructure.connectors import describe_connector

        return describe_connector(name)

    def create_connector(self, name: str, *, user_id: str) -> object:
        from src.infrastructure.connectors import discover_connectors
        from src.infrastructure.persistence.database.user_context import user_context

        config = discover_connectors().get(name)
        if config is None:
            raise ValueError(f"Unknown connector: {name}")
        with user_context(user_id):
            return config["factory"]()

    def artist_url(self, name: str, artist_id: str) -> str | None:
        from src.infrastructure.connectors._shared.external_urls import (
            connector_artist_url,
        )

        return connector_artist_url(name, artist_id)

    def album_url(self, album: ConnectorAlbum) -> str | None:
        from src.infrastructure.connectors._shared.external_urls import (
            connector_album_url,
        )

        return connector_album_url(album)

    def track_url(self, name: str, track_id: str) -> str | None:
        from src.infrastructure.connectors._shared.external_urls import (
            connector_track_url,
        )

        return connector_track_url(name, track_id)

    def playlist_url(
        self, name: str, identifier: str, raw_metadata: Mapping[str, JsonValue]
    ) -> str | None:
        from src.infrastructure.connectors._shared.external_urls import (
            connector_playlist_url,
        )

        return connector_playlist_url(name, identifier, raw_metadata)


def descriptors_with(*capabilities: Capability) -> list[ConnectorDescriptor]:
    """The registered connectors that declare any of these, ordered by name."""
    return sorted(
        (
            descriptor
            for descriptor in default_connector_catalog().list_descriptors()
            if descriptor.capabilities.intersection(capabilities)
        ),
        key=attrgetter("name"),
    )


def default_connector_catalog() -> ConnectorCatalog:
    """Build the default connector catalog (approved infrastructure bridge).

    Function-scoped so the layer edge stays narrow. Lives beside the protocol
    it provides so the bridge has one home rather than a copy per use case —
    the same arrangement as ``metric_config.default_metric_config``.
    """
    return _DiscoveryConnectorCatalog()
