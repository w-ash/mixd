"""Migration 077 on cached playlists of every stored shape.

Marked ``slow``: spins a dedicated container and runs the chain to 076 first.
"""

from collections.abc import Iterator
import json
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "076_apple_plays_polled"
_HEAD = "077_playlist_cover_and_count"

pytestmark = pytest.mark.slow


@pytest.fixture
def engine(migration_db: str) -> Iterator[sa.Engine]:
    command.upgrade(alembic_config(), _PRE)
    engine = sa.create_engine(migration_db)
    yield engine
    engine.dispose()


def _cache(engine: sa.Engine, name: str, raw_metadata: object, songs: int = 0) -> None:
    """The insert of the release before 077, which doesn't name the columns."""
    items = [
        {"connector_track_identifier": f"t{i}", "position": i} for i in range(songs)
    ]
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO connector_playlists (id, connector_name,"
                " connector_playlist_identifier, name, is_public, collaborative,"
                " items, raw_metadata, last_updated, created_at, updated_at)"
                " VALUES (:id, 'spotify', :name, :name, false, false,"
                " CAST(:items AS jsonb), CAST(:raw AS jsonb), now(), now(), now())"
            ),
            {
                "id": uuid.uuid7(),
                "name": name,
                "items": json.dumps(items),
                "raw": json.dumps(raw_metadata),
            },
        )


def _columns(engine: sa.Engine) -> dict[str, tuple[str | None, int | None]]:
    with engine.connect() as conn:
        closed = "SELECT count(*) FROM connector_playlists WHERE NOT can_add"
        assert conn.scalar(sa.text(closed)) == 0
        return {
            row.name: (row.cover_url, row.track_count)
            for row in conn.execute(
                sa.text("SELECT name, cover_url, track_count FROM connector_playlists")
            )
        }


def test_every_stored_shape_goes_up_down_and_up(engine: sa.Engine) -> None:
    cfg = alembic_config()
    cover = [{"url": "https://i.example/big.jpg"}, {"url": "https://i.example/s.jpg"}]
    _cache(engine, "listed", {"images": cover, "total_tracks": 247})
    _cache(engine, "no cover", {"images": [], "total_tracks": 3}, songs=2)
    _cache(engine, "null cover", {"images": None, "total_tracks": None}, songs=2)
    _cache(engine, "songs, no total", {"images": [{"url": ""}]}, songs=2)
    _cache(engine, "empty", {"images": [{}], "total_tracks": 0})
    _cache(engine, "never counted", {})
    filled = {
        "listed": ("https://i.example/big.jpg", 247),
        "no cover": (None, 3),
        "null cover": (None, 2),
        "songs, no total": (None, 2),
        "empty": (None, 0),
        "never counted": (None, None),
    }

    command.upgrade(cfg, _HEAD)
    assert _columns(engine) == filled

    _cache(engine, "written by the old release", {"total_tracks": 5})
    assert _columns(engine)["written by the old release"] == (None, None)

    command.downgrade(cfg, _PRE)
    command.upgrade(cfg, _HEAD)
    assert _columns(engine) == filled | {"written by the old release": (None, 5)}
