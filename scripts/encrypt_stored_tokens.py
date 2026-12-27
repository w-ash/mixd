#!/usr/bin/env python3
"""Encrypt the sign-ins that were stored before the server had a key.

mixd encrypts a sign-in when it writes one, so a sign-in that is rarely written stays
readable in the database. Run this once after ``TOKEN_ENCRYPTION_KEY`` is set. A run
without ``--apply`` only counts. It connects as the table owner and prints counts,
never a user, a sign-in or the key.

It changes nothing if a stored value can't be read with this key, because then the
server has had another one.

Usage:
    uv run python scripts/encrypt_stored_tokens.py [--apply]
"""

import asyncio
from collections import Counter
from typing import Annotated

from attrs import define, field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
import typer

from scripts._owner_target import print_owner_target
from src.config.settings import settings
from src.infrastructure.persistence.database.models import DBOAuthToken
from src.infrastructure.persistence.database.system_engine import get_system_session
from src.infrastructure.persistence.repositories.token_encryption import (
    SENSITIVE_FIELDS,
    decrypt_field,
    encrypt_field,
    is_encrypted,
)


@define(frozen=True, slots=True)
class Tally:
    """How many stored values there are of each kind, by service."""

    readable: Counter[str] = field(factory=Counter[str])
    encrypted: Counter[str] = field(factory=Counter[str])
    locked: Counter[str] = field(factory=Counter[str])


class WrongKeyError(Exception):
    """A stored value was encrypted with another key."""


async def encrypt_stored(session: AsyncSession, *, apply: bool) -> Tally:
    """Count the stored secrets, and with ``apply`` encrypt the readable ones.

    The rows stay locked until the commit, so a sign-in that is renewed meanwhile
    waits and isn't overwritten.

    Raises:
        WrongKeyError: If ``apply`` is set and a value can't be read with this key.
    """
    # The owner's session must see every user's rows, or fail.
    _ = await session.execute(text("SET LOCAL row_security = off"))
    rows = (
        await session.scalars(
            select(DBOAuthToken).order_by(DBOAuthToken.id).with_for_update()
        )
    ).all()
    tally = Tally()
    readable: list[tuple[DBOAuthToken, str, str]] = []
    for row in rows:
        for name in sorted(SENSITIVE_FIELDS):
            value: str | None = getattr(row, name)
            if not value:
                continue
            if not is_encrypted(value):
                tally.readable[row.service] += 1
                readable.append((row, name, value))
            elif decrypt_field(value) is None:
                tally.locked[row.service] += 1
            else:
                tally.encrypted[row.service] += 1
    if not apply:
        return tally
    if tally.locked:
        raise WrongKeyError
    for row, name, value in readable:
        secret = encrypt_field(value)
        if secret == value or decrypt_field(secret) != value:
            raise WrongKeyError
        setattr(row, name, secret)
    await session.flush()
    return tally


def print_tally(tally: Tally) -> None:
    for words, counts in (
        ("readable by anyone", tally.readable),
        ("encrypted", tally.encrypted),
        ("encrypted with another key", tally.locked),
    ):
        services = ", ".join(f"{name} {n}" for name, n in sorted(counts.items()))
        print(f"{words}: {counts.total()}{f' ({services})' if services else ''}")


async def _run(*, apply: bool) -> None:
    async with get_system_session() as session:
        print_tally(await encrypt_stored(session, apply=apply))
    if apply:
        async with get_system_session() as session:
            print("\nNow:")
            print_tally(await encrypt_stored(session, apply=False))


def main(
    *,
    apply: Annotated[
        bool, typer.Option("--apply", help="Encrypt them. Without it, only count.")
    ] = False,
) -> None:
    """Encrypt the sign-ins that are stored as plain text."""
    if not settings.security.token_encryption_key.get_secret_value():
        print(
            "TOKEN_ENCRYPTION_KEY isn't set here, so there is nothing to encrypt with."
        )
        raise typer.Exit(1)
    _ = print_owner_target()
    if apply:
        _ = typer.confirm("Write to this database?", abort=True)
    try:
        asyncio.run(_run(apply=apply))
    except WrongKeyError:
        print(
            "\nREFUSED: a stored value was encrypted with another key. Nothing was"
            " changed. Run this without --apply to see where."
        )
        raise typer.Exit(1) from None


if __name__ == "__main__":
    typer.run(main)
