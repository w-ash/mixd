"""The error for a service that the user has to sign in to."""

from src.domain.entities.connector import Connection, ConnectorDescriptor
from src.domain.exceptions import ConnectorAuthRequiredError


def sign_in_error(
    service: ConnectorDescriptor, connection: Connection
) -> ConnectorAuthRequiredError:
    """Ask for a new sign-in, with what is wrong with this one.

    The caller decides if it has to. A sign-in that looks usable gets ``reconnect``.
    """
    return ConnectorAuthRequiredError(
        service.name,
        "reconnect" if connection.state == "usable" else connection.state,
        label=service.display_name,
        missing_scopes=connection.missing_scopes,
    )
