"""Migration 075 on stored non-matches of every kind, for two users.

Marked ``slow``: spins a dedicated container and runs the chain to 074 first.
"""

from collections.abc import Iterator
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "074_sync_target_names"
_HEAD = "075_song_not_on_service"

_SONG = uuid.uuid7()
_AT_SERVICE = uuid.uuid7()

pytestmark = pytest.mark.slow


@pytest.fixture
def engine(migration_db: str) -> Iterator[sa.Engine]:
    command.upgrade(alembic_config(), _PRE)
    engine = sa.create_engine(migration_db)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tracks (id, user_id, title, artists, created_at,"
                " updated_at) VALUES (:id, 'u1', 'Creep', '{}', now(), now())"
            ),
            {"id": _SONG},
        )
        conn.execute(
            sa.text(
                "INSERT INTO connector_tracks (id, connector_name,"
                " connector_track_identifier, title, artists, raw_metadata,"
                " last_updated, created_at, updated_at)"
                " VALUES (:id, 'spotify', 'sp1', 'Creep', '{}', '{}', now(), now(),"
                " now())"
            ),
            {"id": _AT_SERVICE},
        )
    yield engine
    engine.dispose()


_NEGATIVES = sa.table(
    "resolution_negatives",
    *(
        sa.column(name)
        for name in (
            "id",
            "user_id",
            "kind",
            "connector_name",
            "connector_track_id",
            "candidate_track_id",
            "matcher_version",
            "consecutive_misses",
            "created_at",
            "updated_at",
        )
    ),
)


def _remember(engine: sa.Engine, user: str, kind: str, *key: str) -> None:
    """The upsert of one kind, which finds its index by the kind."""
    stored = _NEGATIVES.c
    row = {
        "id": uuid.uuid7(),
        "user_id": user,
        "kind": kind,
        "connector_name": "spotify",
        "connector_track_id": None if kind == "not_on_service" else _AT_SERVICE,
        "candidate_track_id": None if kind == "no_match" else _SONG,
        "matcher_version": "v1",
        "consecutive_misses": 1,
        "created_at": sa.func.now(),
        "updated_at": sa.func.now(),
    }
    with engine.begin() as conn:
        conn.execute(
            pg_insert(_NEGATIVES)
            .values(row)
            .on_conflict_do_update(
                index_elements=["user_id", *key],
                index_where=stored.kind == kind,
                set_={"consecutive_misses": stored.consecutive_misses + 1},
            )
        )


def _no_match(engine: sa.Engine, user: str) -> None:
    _remember(engine, user, "no_match", "connector_track_id", "connector_name")


def _rejected(engine: sa.Engine, user: str) -> None:
    _remember(engine, user, "rejected_pair", "connector_track_id", "candidate_track_id")


def _not_on_service(engine: sa.Engine, user: str) -> None:
    _remember(engine, user, "not_on_service", "candidate_track_id", "connector_name")


def _insert(
    engine: sa.Engine,
    kind: str,
    *,
    at_service: uuid.UUID | None,
    song: uuid.UUID | None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO resolution_negatives (id, user_id, kind, connector_name,"
                " connector_track_id, candidate_track_id, matcher_version,"
                " created_at, updated_at) VALUES (:id, 'u1', :kind, 'spotify',"
                " :at_service, :song, 'v1', now(), now())"
            ),
            {"id": uuid.uuid7(), "kind": kind, "at_service": at_service, "song": song},
        )


def _rows(engine: sa.Engine) -> list[tuple]:
    with engine.connect() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                sa.text(
                    "SELECT user_id, kind, consecutive_misses"
                    " FROM resolution_negatives ORDER BY 1, 2"
                )
            )
        ]


def test_every_kind_goes_up_down_and_up(engine: sa.Engine) -> None:
    cfg = alembic_config()
    for user in ("u1", "u2"):
        _no_match(engine, user)
        _rejected(engine, user)

    command.upgrade(cfg, _HEAD)
    # The release before this one goes on with its two kinds.
    for user in ("u1", "u2"):
        _no_match(engine, user)
        _rejected(engine, user)
        _not_on_service(engine, user)
    _not_on_service(engine, "u1")

    assert _rows(engine) == [
        ("u1", "no_match", 2),
        ("u1", "not_on_service", 2),
        ("u1", "rejected_pair", 2),
        ("u2", "no_match", 2),
        ("u2", "not_on_service", 1),
        ("u2", "rejected_pair", 2),
    ]

    command.downgrade(cfg, _PRE)
    _no_match(engine, "u1")

    kept = [
        ("u1", "no_match", 3),
        ("u1", "rejected_pair", 2),
        ("u2", "no_match", 2),
        ("u2", "rejected_pair", 2),
    ]
    assert _rows(engine) == kept
    with pytest.raises(sa.exc.IntegrityError):
        _insert(engine, "not_on_service", at_service=None, song=_SONG)

    command.upgrade(cfg, _HEAD)

    assert _rows(engine) == kept


@pytest.mark.parametrize(
    ("kind", "names"),
    [
        ("not_on_service", {"at_service": _AT_SERVICE, "song": _SONG}),
        ("not_on_service", {"at_service": None, "song": None}),
        ("no_match", {"at_service": None, "song": None}),
        ("rejected_pair", {"at_service": None, "song": _SONG}),
    ],
)
def test_a_kind_names_what_it_is_about_and_nothing_else(
    engine: sa.Engine, kind: str, names: dict[str, uuid.UUID | None]
) -> None:
    """A row that names other things would be in no unique index."""
    command.upgrade(alembic_config(), _HEAD)

    with pytest.raises(sa.exc.IntegrityError, match="kind_candidate"):
        _insert(engine, kind, **names)
