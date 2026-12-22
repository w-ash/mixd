"""Alembic environment configuration."""

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from src.config import get_owner_database_url
from src.infrastructure.persistence.database.models import DatabaseModel

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
target_metadata = DatabaseModel.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.
    """
    context.configure(
        url=get_owner_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def _require_schema_owner(connection: Connection) -> None:
    """Refuse a role that does not have the rights of the schema's owner.

    The row-level security policies hide every row from such a role. A
    migration that only changes data would then do nothing, and Alembic would
    still record it as done. A new database has no ``alembic_version`` yet.
    """
    owns_schema = connection.scalar(
        text(
            "SELECT pg_has_role(current_user, relowner, 'USAGE') "
            "FROM pg_class WHERE oid = to_regclass('alembic_version')"
        )
    )
    # Alembic commits only a transaction that it opened itself.
    connection.rollback()
    if owns_schema is False:
        raise RuntimeError(
            "This database role does not own the schema, so migrations cannot run. "
            "Set MIGRATION_DATABASE_URL to the owner role's URL."
        )


def do_run_migrations(connection: Connection) -> None:
    _require_schema_owner(connection)
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # A migration's locks end with it, and a failure keeps the ones before.
        transaction_per_migration=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run migrations in an async context."""
    connectable = create_async_engine(get_owner_database_url(), poolclass=pool.NullPool)

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
