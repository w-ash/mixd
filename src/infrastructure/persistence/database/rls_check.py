"""Startup check: does PostgreSQL apply the row-level security policies?"""

from typing import cast

from sqlalchemy import text

from src.config import get_logger
from src.infrastructure.persistence.database.db_connection import get_engine

logger = get_logger(__name__)


async def log_rls_enforcement() -> None:
    """Log whether the policies filter the rows that the app's role sees.

    ``row_security_active`` is false for a superuser and for a role with
    ``BYPASSRLS``: the policies then exist but filter nothing. A failed check
    is logged and never raised, because the app must start without it.
    """
    try:
        async with get_engine().connect() as conn:
            result = await conn.execute(
                text("SELECT current_user, row_security_active('tracks')")
            )
            role, enforced = cast(tuple[str, bool], result.one())
    except Exception as e:
        logger.warning(
            "Could not check row-level security", error_type=type(e).__name__
        )
        return
    if enforced:
        logger.info("Row-level security is enforcing", db_role=role)
    else:
        logger.warning(
            "Row-level security is NOT enforcing: the database role bypasses it",
            db_role=role,
        )


__all__ = ["log_rls_enforcement"]
