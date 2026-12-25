"""Migration 071 on a library: filled, undone, and applied again.

The integration harness migrates an empty database. Only rows show that each name
gets the key that the app compares, for every user, and that an identified artist
is asked about again.

Marked ``slow``: spins a dedicated container and runs the chain to 070 first.
"""

from collections.abc import Mapping
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "070_repair_credit_names"
_HEAD = "071_artist_groups"

pytestmark = pytest.mark.slow


def _artists(engine: sa.Engine) -> Mapping[str, tuple]:
    """The key, lead and page of each artist by name, and whether it is due."""
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT name, name_key, lead_id, page_mbid, enriched_at IS NULL "
                "FROM artists"
            )
        )
        return {name: tuple(values) for name, *values in rows}


def test_the_chain_fills_drops_and_refills_the_name_keys(migration_db: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO artists (id, user_id, name, mbid, enriched_at, "
                "created_at, updated_at) "
                "VALUES (:id, :user, :name, :mbid, now(), now(), now())"
            ),
            [
                {"id": uuid.uuid7(), "user": user, "name": name, "mbid": mbid}
                for user, name, mbid in (
                    ("u1", "The Beatles", "mb-1"),
                    ("u2", "Björk", None),
                    ("u2", "!!!", None),
                )
            ],
        )

    command.upgrade(cfg, _HEAD)

    filled = {
        "The Beatles": ("beatles", None, None, True),
        "Björk": ("bjork", None, None, False),
        "!!!": ("!!!", None, None, False),
    }
    assert _artists(engine) == filled

    # The release before this one still runs when the migration ends.
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO artists (id, user_id, name, created_at, updated_at) "
                "VALUES (:id, 'u1', 'Mono', now(), now())"
            ),
            {"id": uuid.uuid7()},
        )
    assert _artists(engine)["Mono"] == (None, None, None, True)

    # A group and an answer do not stop the way down.
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO artist_answers (user_id, artist_id, other_id, same, "
                "answered_at) SELECT 'u2', min(id::text)::uuid, max(id::text)::uuid, "
                "TRUE, now() FROM artists WHERE user_id = 'u2'"
            )
        )
        conn.execute(
            sa.text(
                "UPDATE artists SET lead_id = (SELECT id FROM artists WHERE name = "
                "'!!!') WHERE name = 'Björk'"
            )
        )
    command.downgrade(cfg, _PRE)

    inspector = sa.inspect(engine)
    assert not inspector.has_table("artist_answers")
    assert {"lead_id", "page_mbid", "name_key"}.isdisjoint(
        column["name"] for column in inspector.get_columns("artists")
    )

    command.upgrade(cfg, _HEAD)

    assert _artists(engine) == filled | {"Mono": ("mono", None, None, True)}
    engine.dispose()
