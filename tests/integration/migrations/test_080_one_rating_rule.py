"""Migration 080 on playlists with several rating rules, of several users.

Marked ``slow``: spins a dedicated container and runs the chain before it first.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
import uuid

from alembic.script import ScriptDirectory
import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_HEAD = "080_one_rating_rule"

pytestmark = pytest.mark.slow

_RAN = datetime(2026, 12, 1, tzinfo=UTC)


def _before() -> str:
    before = ScriptDirectory.from_config(alembic_config()).get_revision(_HEAD)
    assert isinstance(before.down_revision, str)
    return before.down_revision


@pytest.fixture
def engine(migration_db: str) -> Iterator[sa.Engine]:
    command.upgrade(alembic_config(), _before())
    engine = sa.create_engine(migration_db)
    yield engine
    engine.dispose()


def _insert(conn: sa.Connection, table: str, **values: object) -> uuid.UUID:
    row = {"id": uuid.uuid7(), **values}
    now = sa.func.now()
    columns = [sa.column(name) for name in (*row, "created_at", "updated_at")]
    conn.execute(
        sa.insert(sa.table(table, *columns)).values(
            **row, created_at=now, updated_at=now
        )
    )
    return row["id"]


def _playlist(conn: sa.Connection, name: str) -> uuid.UUID:
    return _insert(
        conn,
        "connector_playlists",
        connector_name="spotify",
        connector_playlist_identifier=name,
        name=name,
        is_public=False,
        collaborative=False,
        items=sa.text("'[]'::jsonb"),
        raw_metadata=sa.text("'{}'::jsonb"),
        last_updated=_RAN,
    )


def test_a_rule_gets_the_name_of_a_playlist_only_if_its_user_still_has_it(
    engine: sa.Engine,
) -> None:
    with engine.begin() as conn:
        playlist = _playlist(conn, "Road Trip")
        for user in ("ann", "bob"):
            _ = _insert(
                conn,
                "playlist_assignments",
                user_id=user,
                connector_playlist_id=playlist,
                action_type="add_tag",
                action_value="gym",
            )
        _ = _insert(
            conn,
            "user_connector_playlists",
            user_id="ann",
            connector_playlist_id=playlist,
            listed=True,
        )

    command.upgrade(alembic_config(), _HEAD)

    with engine.connect() as conn:
        rows = conn.execute(
            sa.text("SELECT user_id, playlist_name FROM playlist_assignments")
        ).all()
    assert {tuple(row) for row in rows} == {("ann", "Road Trip"), ("bob", None)}


def _rules(engine: sa.Engine) -> set[tuple[str, str, str]]:
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT p.name, r.user_id, r.action_value FROM playlist_assignments r"
                " JOIN connector_playlists p ON p.id = r.connector_playlist_id"
            )
        )
        return {(name, user, value) for name, user, value in rows}


def test_a_playlist_keeps_its_strongest_rating(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        both, one = _playlist(conn, "both"), _playlist(conn, "one")
        rule_of: dict[str, uuid.UUID] = {}
        for playlist, user, action, value in (
            (both, "ann", "set_preference", "nah"),
            (both, "ann", "set_preference", "star"),
            (both, "ann", "set_preference", "hmm"),
            (both, "ann", "add_tag", "gym"),
            (both, "ann", "add_tag", "late"),
            (both, "bob", "set_preference", "yah"),
            (one, "ann", "set_preference", "nah"),
        ):
            rule_of[f"{user} {value} {playlist == both}"] = _insert(
                conn,
                "playlist_assignments",
                user_id=user,
                connector_playlist_id=playlist,
                action_type=action,
                action_value=value,
            )
        song = _insert(
            conn, "tracks", title="T", user_id="ann", artists=sa.text("'{}'::jsonb")
        )
        for rule in ("ann star True", "ann nah True"):
            _ = _insert(
                conn,
                "playlist_assignment_members",
                user_id="ann",
                assignment_id=rule_of[rule],
                track_id=song,
                synced_at=_RAN,
            )

    command.upgrade(alembic_config(), _HEAD)

    kept = {
        ("both", "ann", "star"),
        ("both", "ann", "gym"),
        ("both", "ann", "late"),
        ("both", "bob", "yah"),
        ("one", "ann", "nah"),
    }
    assert _rules(engine) == kept
    with engine.connect() as conn:
        ran = conn.execute(
            sa.text(
                "SELECT action_value, last_run_at FROM playlist_assignments"
                " WHERE last_run_at IS NOT NULL"
            )
        ).all()
    assert [tuple(row) for row in ran] == [("star", _RAN)]
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _ = _insert(
            conn,
            "playlist_assignments",
            user_id="ann",
            connector_playlist_id=one,
            action_type="set_preference",
            action_value="star",
        )

    # A removed rule stays, and its place is free for the same rule and for another.
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE playlist_assignments SET removed_at = now()"
                " WHERE user_id = 'ann' AND action_value IN ('star', 'gym')"
            )
        )
        for action, value in (("set_preference", "star"), ("add_tag", "gym")):
            _ = _insert(
                conn,
                "playlist_assignments",
                user_id="ann",
                connector_playlist_id=both,
                action_type=action,
                action_value=value,
            )

    engine.dispose()
    command.downgrade(alembic_config(), _before())
    assert _rules(engine) == kept
    with engine.connect() as conn:
        # The removed ones are gone, or the old unique key would refuse them.
        assert conn.scalar(sa.text("SELECT count(*) FROM playlist_assignments")) == len(
            kept
        )
    command.upgrade(alembic_config(), _HEAD)
    assert _rules(engine) == kept
