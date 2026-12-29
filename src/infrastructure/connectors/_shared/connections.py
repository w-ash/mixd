"""Whether a user's stored sign-in to a service works.

The one reader of stored tokens for that question. The status cards, the check
before a sync, the play poller, the importers and the CLI all ask here, and the
domain's ``judge_connection`` decides.
"""

from collections.abc import Collection, Mapping
import time
from typing import Final

from src.domain.entities.connector import (
    Capability,
    Connection,
    StoredSignIn,
    judge_connection,
)
from src.domain.exceptions import ConnectorAuthRequiredError, SignInProblem
from src.infrastructure.connectors._shared.token_storage import (
    REJECTED_MARKER,
    StoredToken,
    TokenStorage,
    get_held_token_storage,
    get_token_storage,
)
from src.infrastructure.connectors.protocols import SignInRules

_SECRETS: Final = ("access_token", "refresh_token", "session_key")


def sign_in_rules(service: str) -> SignInRules:
    """What a service declares about its users' sign-ins."""
    from src.infrastructure.connectors.discovery import discover_connectors

    return discover_connectors()[service].get("sign_in") or SignInRules()


def service_label(service: str) -> str:
    """The display name that a service declares."""
    from src.infrastructure.connectors.discovery import discover_connectors

    config = discover_connectors().get(service)
    return config["display_name"] if config else service


def sign_in_required(
    service: str,
    reason: SignInProblem = "reconnect",
    *,
    missing_scopes: Collection[str] = (),
) -> ConnectorAuthRequiredError:
    """The error that asks the user to sign in to a service."""
    return ConnectorAuthRequiredError(
        service,
        reason,
        label=service_label(service),
        missing_scopes=missing_scopes,
    )


def _stored_sign_in(token: StoredToken, rules: SignInRules) -> StoredSignIn:
    """What a stored token says about the sign-in, without its secrets."""
    extra = token.get("extra_data") or {}
    account_id = extra.get("account_id")
    country = extra.get(rules.country_key) if rules.country_key else None
    renewable = bool(token.get("refresh_token"))
    ends_at = token.get("expires_at") or None
    if renewable:
        # The access token's end says nothing: a refresh gets a new one. The
        # sign-in ends when the service says so, counted from the sign-in.
        signed_in_at = extra.get("authorized_at")
        ends_at = (
            signed_in_at + int(rules.lifetime.total_seconds())
            if rules.lifetime is not None and isinstance(signed_in_at, int)
            else None
        )
    return StoredSignIn(
        account_name=token.get("account_name"),
        account_id=account_id if isinstance(account_id, str) else None,
        scopes=frozenset((token.get("scope") or "").split()),
        renewable=renewable,
        rejected=bool(extra.get(REJECTED_MARKER))
        or not any(token.get(secret) for secret in _SECRETS),
        ends_at=ends_at,
        country=country if isinstance(country, str) else None,
    )


def connection_of(
    service: str,
    user_id: str,
    token: StoredToken | None,
    capability: Capability | None = None,
) -> Connection:
    """Judge a token that the caller has already read."""
    rules = sign_in_rules(service)
    if token is not None:
        sign_in = _stored_sign_in(token, rules)
    else:
        sign_in = rules.from_settings(user_id) if rules.from_settings else None
    return judge_connection(
        sign_in,
        needs=rules.scopes.get(capability, ()) if capability else (),
        now=time.time(),
    )


async def load_connection(
    service: str,
    user_id: str,
    capability: Capability | None = None,
    *,
    storage: TokenStorage | None = None,
) -> Connection:
    """Read a user's stored sign-in and judge it for one use."""
    token = await (storage or get_token_storage()).load_token(service, user_id)
    return connection_of(service, user_id, token, capability)


async def require_connection(
    service: str, user_id: str, capability: Capability | None = None
) -> Connection:
    """Like ``load_connection``, but raise unless the sign-in works for the use.

    Asks the service first where it renews its sign-ins, because one that has
    ended since the last look still looks usable in the store.

    Raises:
        ConnectorAuthRequiredError: The user has to sign in to the service.
    """
    storage = get_token_storage()
    if refresh := sign_in_rules(service).refresh:
        await refresh(user_id, storage)
    connection = await load_connection(service, user_id, capability, storage=storage)
    if connection.state != "usable":
        raise sign_in_required(
            service, connection.state, missing_scopes=connection.missing_scopes
        )
    return connection


async def load_required_access_token(
    storage: TokenStorage, service: str, user_id: str
) -> str:
    """The stored ``access_token`` of a service whose token can't be renewed.

    Raises:
        ConnectorAuthRequiredError: The user has to sign in to the service.
    """
    stored = await storage.load_token(service, user_id)
    token = stored.get("access_token") if stored else None
    if not token:
        raise sign_in_required(service, "reconnect" if stored else "not_connected")
    return token


async def load_connections(
    uses: Mapping[str, tuple[str, Capability]], user_id: str
) -> dict[str, Connection]:
    """Judge several uses, each a service and a capability, in one token read."""
    services = sorted({service for service, _ in uses.values()})
    tokens = await get_token_storage().load_tokens(services, user_id)
    return {
        name: connection_of(service, user_id, tokens.get(service), capability)
        for name, (service, capability) in uses.items()
    }


class StoredConnections:
    """The ``ConnectionProvider`` over the token store."""

    async def connection(
        self, service: str, user_id: str, capability: Capability | None = None
    ) -> Connection:
        """The verdict for one use, or for the sign-in as such."""
        return await load_connection(service, user_id, capability)

    async def recent_connection(
        self, service: str, user_id: str, capability: Capability
    ) -> Connection:
        """The verdict for one use, from memory while the sign-in works.

        One that doesn't work is not held: the user mends it, perhaps in the CLI.
        """
        held = get_held_token_storage()
        connection = await load_connection(service, user_id, capability, storage=held)
        if not connection.usable:
            held.let_go(service, user_id)
        return connection
