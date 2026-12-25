"""What each service's card says about a user's connection."""

import asyncio

from src.domain.entities.connector import CREDENTIAL_AUTH_METHODS, ConnectorStatus
from src.infrastructure.connectors._shared.connections import connection_of
from src.infrastructure.connectors._shared.token_storage import (
    StoredToken,
    TokenStorage,
    get_token_storage,
)
from src.infrastructure.connectors.protocols import ConnectorConfig, SignInRules


def _cached_count(
    count: tuple[str, str] | None, token: StoredToken | None
) -> str | None:
    """The count that the connector caches on the sign-in, "1,204 releases".

    Zero still shows: it invites the user to start, and is no error.
    """
    if count is None or token is None:
        return None
    key, noun = count
    value = (token.get("extra_data") or {}).get(key)
    return f"{value:,} {noun}" if isinstance(value, int) else None


async def get_connector_status(
    name: str, config: ConnectorConfig, user_id: str, storage: TokenStorage
) -> ConnectorStatus:
    """One service's status, from the stored sign-in.

    Only a connector that declares a ``refresh`` can cost a request here,
    because this runs on every visit to the page of the cards.
    """
    rules = config.get("sign_in") or SignInRules()
    token: StoredToken | None = None
    if config["auth_method"] in CREDENTIAL_AUTH_METHODS:
        if rules.refresh:
            await rules.refresh(user_id, storage)
        token = await storage.load_token(name, user_id)
    return ConnectorStatus(
        name=name,
        auth_method=config["auth_method"],
        connection=connection_of(name, user_id, token),
        permission_missing=any(
            connection_of(name, user_id, token, capability).state == "scope_missing"
            for capability in rules.scopes
        ),
        detail=_cached_count(rules.cached_count, token),
    )


async def get_all_connector_statuses(user_id: str) -> list[ConnectorStatus]:
    """The status of every registered connector, in the registry's order."""
    from src.infrastructure.connectors.discovery import discover_connectors

    storage = get_token_storage()
    async with asyncio.TaskGroup() as tg:
        tasks = [
            tg.create_task(get_connector_status(name, config, user_id, storage))
            for name, config in discover_connectors().items()
        ]
    return [task.result() for task in tasks]
