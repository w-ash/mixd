"""Checks for scripts that connect as the table owner.

The owner URL can point at a different database from ``DATABASE_URL``, so each
script names its target before it connects.
"""

from sqlalchemy.engine import make_url
import typer

from src.config.settings import database_host_and_mode, get_owner_database_url
from src.infrastructure.persistence.database.user_context import (
    DefaultUserOnRemoteDatabaseError,
    refuse_default_user_on_remote,
)


def print_owner_target() -> str:
    """Print the owner database's host and name, and return its URL."""
    db_url = get_owner_database_url()
    host, mode = database_host_and_mode(db_url)
    parsed = make_url(db_url)
    name = parsed.query.get("dbname", parsed.database)
    print(f"\ntarget database: {name} on {host} ({mode})")
    return db_url


def confirm_repair_target(*, user: str, apply: bool) -> None:
    """Print the target, refuse the local-only user, and confirm a write."""
    db_url = print_owner_target()
    try:
        refuse_default_user_on_remote(user, db_url)
    except DefaultUserOnRemoteDatabaseError as refusal:
        print(f"\nREFUSED: {refusal}\nPass --user with a real account.")
        raise typer.Exit(1) from None
    if apply:
        _ = typer.confirm("Write to this database?", abort=True)
