"""One contract suite for every registered connector.

A connector declares what it can do. These tests run over the registry, so a new
connector is covered without an edit here: what it declares has to work, and it
has to go by one name.
"""

from collections.abc import Iterator
import inspect
from typing import get_args

import pytest

from src.application.connector_protocols import CAPABILITY_BACKING
from src.application.workflows.context import ConnectorRegistryImpl
from src.domain.entities.connector import Capability
from src.infrastructure.connectors._shared.inward_track_resolver import (
    InwardTrackResolver,
)
from src.infrastructure.connectors._shared.matching_provider import BaseMatchingProvider
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.connectors.protocols import ConnectorConfig
from src.infrastructure.persistence.database.user_context import user_context
from src.infrastructure.services.play_import_registry import PlayImportServiceRegistry
from tests.fixtures import make_mock_uow

_CONNECTORS = sorted(discover_connectors())


@pytest.fixture(autouse=True)
def _as_user() -> Iterator[None]:
    """A connector reads its user when it is built."""
    with user_context("test-user"):
        yield


def _unbacked(config: ConnectorConfig) -> set[Capability]:
    """The capabilities that a connector declares with nothing behind them."""
    connector = config["factory"]()
    importers = config.get("play_importer_factories", {})

    def is_backed(capability: Capability) -> bool:
        backing = CAPABILITY_BACKING[capability]
        if isinstance(backing, str):
            return backing in importers
        return isinstance(connector, backing)

    return {c for c in config["capabilities"] if not is_backed(c)}


class TestCapabilities:
    """What a connector declares is what it can do."""

    @pytest.mark.parametrize("name", _CONNECTORS)
    def test_everything_a_connector_declares_has_something_behind_it(self, name: str):
        assert _unbacked(discover_connectors()[name]) == set()

    def test_a_connector_with_nothing_behind_its_capabilities_is_found(self):
        spotify = discover_connectors()["spotify"]
        hollow = spotify | {"factory": object, "play_importer_factories": {}}

        assert _unbacked(hollow) == spotify["capabilities"]

    def test_every_capability_is_in_the_table(self):
        assert set(CAPABILITY_BACKING) == set(get_args(Capability.__value__))

    def test_a_port_belongs_to_one_capability(self):
        """The resolvers find the capability by its port."""
        assert len(set(CAPABILITY_BACKING.values())) == len(CAPABILITY_BACKING)


class TestRegistry:
    """A workflow gets each connector by its name."""

    def test_every_registered_connector_constructs_once_per_registry(self):
        """A workflow run reuses one HTTP pool per connector."""
        registry = ConnectorRegistryImpl("test-user")

        for name in registry.list_connectors():
            first = registry.get_connector(name)
            assert registry.get_connector(name) is first, name

    def test_an_unknown_connector_is_named_in_the_error(self):
        registry = ConnectorRegistryImpl("test-user")

        with pytest.raises(ValueError, match="Unknown connector: nonexistent"):
            registry.get_connector("nonexistent")


class _RecordingStorage:
    """Holds no token; remembers which services were asked for."""

    def __init__(self) -> None:
        self.asked: set[str] = set()

    async def load_token(self, service: str, user_id: str) -> None:
        self.asked.add(service)


def _concrete_adapters[T](base: type[T]) -> list[type[T]]:
    """Every adapter of a connector package that extends ``base``."""
    found: list[type[T]] = []
    for cls in base.__subclasses__():
        if inspect.isabstract(cls) or "._shared." in cls.__module__:
            found += _concrete_adapters(cls)
        elif cls.__module__.startswith("src.infrastructure.connectors."):
            found.append(cls)
    return found


def _package(cls: type) -> str:
    return cls.__module__.split(".")[3]


class TestOneNamePerConnector:
    """The registry key is the only name that a connector has."""

    async def test_status_and_stored_token_use_the_registry_key(self):
        for name, config in discover_connectors().items():
            storage = _RecordingStorage()

            status = await config["status_fn"]("test-user", storage)

            assert status.name == name
            assert storage.asked <= {name}, name

    async def test_importers_and_resolvers_are_found_under_the_registry_key(self):
        plays = PlayImportServiceRegistry()
        for name, config in discover_connectors().items():
            for kind in config.get("play_importer_factories", {}):
                importer = await plays.create_play_importer(name, kind, make_mock_uow())
                resolver = await plays.create_play_resolver(name)
                assert {_package(type(importer)), _package(type(resolver))} == {name}

    def test_matching_and_resolving_adapters_name_their_package(self):
        providers = {
            _package(cls): cls.__new__(cls).service_name
            for cls in _concrete_adapters(BaseMatchingProvider)
        }
        resolvers = {
            _package(cls): cls.__new__(cls).connector_name
            for cls in _concrete_adapters(InwardTrackResolver)
        }

        assert {"apple", "lastfm", "musicbrainz", "spotify", "tidal"} == set(providers)
        assert {"apple", "lastfm", "spotify", "tidal"} == set(resolvers)
        assert all(package == name for package, name in providers.items())
        assert all(package == name for package, name in resolvers.items())
