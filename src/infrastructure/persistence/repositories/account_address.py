"""The address that an account signs in with, in the sign-in service's own table.

Neon Auth has no call that changes it, so mixd writes to ``neon_auth``. That
schema belongs to the table owner, and the app's role is to have no part in it:
this module opens the owner's session itself, touches the rows of one user, and
hands no session on. An import-linter contract names it.

The caller proves first that the user may have the address
(``interface/api/services/address_change.py``).
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Final

from sqlalchemy import (
    ColumnElement,
    String,
    cast,
    column,
    delete,
    func,
    select,
    table,
    true,
    update,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_logger
from src.domain.exceptions import AddressChangeRefusedError, ServiceUnavailableError
from src.domain.repositories.errors import postgres_sqlstate
from src.infrastructure.persistence.database.models import (
    DBOAuthAuthorizationCode,
    DBOAuthRefreshToken,
)
from src.infrastructure.persistence.database.system_engine import get_system_session

logger = get_logger(__name__)

_UNIQUE_VIOLATION: Final = "23505"
_USER: Final = table(
    "user",
    column("id", String),
    column("email", String),
    column("emailVerified"),
    column("updatedAt"),
    schema="neon_auth",
)
# What the service has sent out and waits for: links and codes.
_VERIFICATION: Final = table(
    "verification", column("value", String), schema="neon_auth"
)


def _is_user(user_id: str) -> ColumnElement[bool]:
    """The token names the user as text. The service's column is a uuid."""
    return cast(_USER.c.id, String) == user_id


@asynccontextmanager
async def _owner_session() -> AsyncGenerator[AsyncSession]:
    """The owner's session. A database error names an address, so none gets out."""
    try:
        async with get_system_session() as session:
            yield session
    except SQLAlchemyError as error:
        sqlstate = postgres_sqlstate(error)
        if sqlstate == _UNIQUE_VIOLATION:
            raise AddressChangeRefusedError("ADDRESS_TAKEN") from None
        logger.error(
            "account_address_database_error",
            error=type(error).__name__,
            sqlstate=sqlstate,
        )
        raise ServiceUnavailableError(
            "The account's address can't be read or changed. Nothing has changed."
        ) from None


async def current_address(user_id: str) -> str | None:
    """The user's address now, which can be newer than the one in their token."""
    async with _owner_session() as session:
        return await session.scalar(select(_USER.c.email).where(_is_user(user_id)))


async def replace_address(user_id: str, *, current: str, new: str) -> None:
    """Give the user a confirmed new address, here and in their MCP sign-ins.

    All or nothing. It raises when the address isn't ``current`` any more, or when
    another account took ``new``.

    A link to set a new password opens the account by the user's id, so one in the
    old mailbox would still work. Those end too, with every other link or code
    that the service keeps under that id.
    """
    async with _owner_session() as session:
        # Waits for a client that renews its token now. The update below then
        # finds the renewed one.
        await session.execute(
            select(DBOAuthRefreshToken.id)
            .where(DBOAuthRefreshToken.user_id == user_id)
            .with_for_update()
        )
        for sign_ins in (DBOAuthRefreshToken, DBOAuthAuthorizationCode):
            await session.execute(
                update(sign_ins).where(sign_ins.user_id == user_id).values(email=new)
            )
        await session.execute(
            delete(_VERIFICATION).where(_VERIFICATION.c.value == user_id)
        )
        changed = await session.scalar(
            update(_USER)
            .where(_is_user(user_id), _USER.c.email == current)
            .values(email=new, emailVerified=true(), updatedAt=func.now())
            .returning(_USER.c.id)
        )
        if changed is None:
            raise AddressChangeRefusedError("ADDRESS_CHANGED")
