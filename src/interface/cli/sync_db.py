"""Synchronous database reads for shell completion and the startup check.

Click calls both synchronously, so they use psycopg directly.
"""

from collections.abc import Generator
from contextlib import contextmanager

import psycopg

from src.config import get_sync_database_url


@contextmanager
def read_as_user(user_id: str) -> Generator[psycopg.Connection]:
    """Open one transaction in which the policies show ``user_id``'s rows.

    The setting is local to the transaction, because a pooled server connection
    keeps a session-level value for its next client.
    """
    with psycopg.connect(get_sync_database_url()) as conn:
        _ = conn.execute("SELECT set_config('app.user_id', %s, true)", (user_id,))
        yield conn


__all__ = ["read_as_user"]
