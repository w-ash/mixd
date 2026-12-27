"""Sessions that run as the table owner, for work that spans every user.

The app's own role sees one user's rows at a time. The few operations that ask
a question about the whole deployment connect here as the owner instead, and so
does the change of an account's address, whose table belongs to the owner. An
import-linter contract names the modules in ``src/`` that may import this one.
Cross-user scripts import it directly.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_owner_database_url
from src.infrastructure.persistence.database.db_connection import (
    create_db_engine,
    create_session_factory,
)
from src.infrastructure.persistence.database.user_context import system_context


def _fail_instead_of_filter(connection: Connection) -> None:
    """Make a query that a policy would filter raise an error instead.

    The owner bypasses the policies, so this changes nothing for it. It matters
    when the owner URL is missing and the app's role connects here: that role
    would otherwise get an empty result that looks like "nothing is running".
    """
    _ = connection.exec_driver_sql("SET LOCAL row_security = off")


@asynccontextmanager
async def get_system_session() -> AsyncGenerator[AsyncSession]:
    """Open a session as the table owner, committed on a clean exit.

    The engine lives only as long as the session. The callers are rare (one per
    startup, one per deploy probe, one per script run), so a second pool would
    only hold a connection open.
    """
    engine = create_db_engine(get_owner_database_url())
    event.listen(engine.sync_engine, "begin", _fail_instead_of_filter)
    try:
        with system_context():
            async with create_session_factory(engine)() as session:
                yield session
                await session.commit()
    finally:
        await engine.dispose()


__all__ = ["get_system_session"]
