"""Dynamic connector discovery and registration.

Scans the connectors package for modules implementing the `get_connector_config()`
interface and builds a cached registry of available connectors.
"""

from collections.abc import Callable
import importlib
import pkgutil
import sys
from typing import cast

from src.config import get_logger
from src.domain.entities.connector import ConnectorDescriptor
from src.infrastructure.connectors._shared.metric_registry import register_metrics
from src.infrastructure.connectors.protocols import ConnectorConfig

logger = get_logger(__name__)

# Lazy-initialized connector registry cache (initialized on first access)
_connectors_cache: dict[str, ConnectorConfig] | None = None


def _load_connector_config(name: str) -> ConnectorConfig | None:
    """Import a connector module and return its config, or None if it has none.

    An ``ImportError`` propagates: every connector is first-party, so a module
    that cannot import is a bug. Swallowing it would cache a reduced registry
    for the process lifetime and serve required connector pickers empty.
    """
    connector_module = importlib.import_module(name)
    if not hasattr(connector_module, "get_connector_config"):
        return None
    get_config = cast(
        "Callable[[], ConnectorConfig]",
        connector_module.get_connector_config,
    )
    return get_config()


def discover_connectors() -> dict[str, ConnectorConfig]:
    """Discover connector configs and register their metric declarations.

    Loads every package exposing ``get_connector_config()`` — the extension
    point for new connectors. Discovery is the single point where connector
    metrics reach the registry (idempotent), keyed by connector name.
    """
    global _connectors_cache

    # Return cached registry if already populated
    if _connectors_cache is not None:
        return _connectors_cache

    discovered: dict[str, ConnectorConfig] = {}

    # Get the connectors package for introspection
    connectors_package = sys.modules["src.infrastructure.connectors"]
    package_path = connectors_package.__name__

    # Use pkgutil to find all modules and subpackages in the package
    for _, name, _ispkg in pkgutil.iter_modules(
        connectors_package.__path__,
        prefix=f"{package_path}.",
    ):
        module_name = name.split(".")[-1]

        # Skip the __init__ module itself and _shared utilities
        if module_name == "__init__" or module_name.startswith("_"):
            continue

        config = _load_connector_config(name)
        if config is not None:
            discovered[module_name] = config
            logger.debug(f"Registered connector: {module_name}")

    logger.info(
        f"Discovered {len(discovered)} connectors: {', '.join(discovered.keys())}",
    )

    # Register each connector's declared metrics with the metric registry
    for connector_name, config in discovered.items():
        register_metrics(
            connector_name,
            config["metrics"],
            config.get("metric_freshness_hours"),
        )

    # Cache the results for subsequent calls
    _connectors_cache = discovered
    return _connectors_cache


def describe_connector(name: str) -> ConnectorDescriptor:
    """What one registered connector declares, in domain terms.

    Raises:
        ValueError: If the connector is not registered.
    """
    config = discover_connectors().get(name)
    if config is None:
        raise ValueError(f"Unknown connector: {name}")
    return ConnectorDescriptor(
        name=name,
        display_name=config["display_name"],
        category=config["category"],
        auth_method=config["auth_method"],
        capabilities=config["capabilities"],
        import_modes=tuple(config.get("play_importer_factories", {})),
        import_options=config.get("import_options", frozenset()),
        likes=config.get("likes"),
        play_polling=config.get("play_polling"),
        scrobbles_for_others=config.get("scrobbles_for_others", False),
        needs_isrc=config.get("needs_isrc", False),
        capability_notes=config.get("capability_notes", {}),
        public_playlist_note=config.get("public_playlist_note"),
        playlist_without_link=config.get("playlist_without_link"),
    )
