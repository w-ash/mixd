"""Migration 070 takes back the artist links that 061 made by position.

Marked ``slow``: spins a dedicated container and runs the chain to 069 first.
"""

import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

pytestmark = pytest.mark.slow

_PRE = "069_artist_enriched_at"
_HEAD = "070_repair_credit_names"
_IDS = {"Disclosure": "sp-disclosure", "Flume": "sp-flume", "Ye": "sp-ye"}


def _insert(conn: sa.Connection, table: str, **values: object) -> uuid.UUID:
    """Insert one row with the bookkeeping columns, and return its id."""
    row_id = uuid.uuid7()
    conn.execute(
        sa
        .Table(table, sa.MetaData(), autoload_with=conn, resolve_fks=False)
        .insert()
        .values(id=row_id, created_at=sa.func.now(), updated_at=sa.func.now(), **values)
    )
    return row_id


def _service_artist(conn: sa.Connection, name: str, canonical: str) -> tuple:
    """Spotify's artist, and the canonical one minted for it."""
    record = _insert(
        conn,
        "connector_artists",
        connector_name="spotify",
        connector_artist_identifier=_IDS[name],
        name=name,
        raw_metadata={},
        last_updated=sa.func.now(),
    )
    artist = _insert(conn, "artists", user_id="default", name=canonical)
    _insert(
        conn,
        "artist_mappings",
        user_id="default",
        artist_id=artist,
        connector_artist_id=record,
        connector_name="spotify",
        match_method="direct",
        confidence=100,
        origin="automatic",
        is_primary=True,
    )
    return record, artist


def _song(
    conn: sa.Connection,
    title: str,
    dump: list[str],
    credits: list[tuple[str, tuple]],
) -> None:
    """A song whose stored credits link each name to the artist beside it."""
    names = {"names": [name for name, _ in credits]}
    track = _insert(
        conn, "tracks", user_id="default", title=title, artists=names, version=1
    )
    record = _insert(
        conn,
        "connector_tracks",
        connector_name="spotify",
        connector_track_identifier=f"sp-{title}",
        title=title,
        artists=names,
        raw_metadata={"artists": [{"id": _IDS[n], "name": n} for n in dump]},
        last_updated=sa.func.now(),
    )
    _insert(
        conn,
        "track_mappings",
        user_id="default",
        track_id=track,
        connector_track_id=record,
        connector_name="spotify",
        match_method="direct_import",
        confidence=100,
        origin="automatic",
        is_primary=True,
    )
    for position, (name, (service_artist, artist)) in enumerate(credits):
        _insert(
            conn,
            "connector_track_artists",
            connector_track_id=record,
            connector_artist_id=service_artist,
            position=position,
            credited_name=name,
        )
        _insert(
            conn,
            "track_artists",
            user_id="default",
            track_id=track,
            artist_id=artist,
            position=position,
            credited_name=name,
        )


def _links(conn: sa.Connection) -> dict[tuple[str, str], tuple[str | None, str | None]]:
    """``(song, credited name)`` to the service's artist and the canonical one."""
    rows = conn.execute(
        sa.text(
            "SELECT t.title, ta.credited_name, ca.name, a.name "
            "FROM track_artists ta JOIN tracks t ON t.id = ta.track_id "
            "JOIN track_mappings tm ON tm.track_id = t.id "
            "JOIN connector_track_artists c "
            "  ON c.connector_track_id = tm.connector_track_id "
            " AND c.position = ta.position "
            "LEFT JOIN connector_artists ca ON ca.id = c.connector_artist_id "
            "LEFT JOIN artists a ON a.id = ta.artist_id"
        )
    )
    return {(title, credit): (service, own) for title, credit, service, own in rows}


def test_wrong_links_go_and_right_ones_stay(migration_db):
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    with engine.begin() as conn:
        # Minted from "You & Me", so Flume's artist is named Disclosure.
        flume = _service_artist(conn, "Flume", canonical="Disclosure")
        disclosure = _service_artist(conn, "Disclosure", canonical="Disclosure")
        ye = _service_artist(conn, "Ye", canonical="Kanye West")
        # The dump has only the remixer.
        _song(conn, "You & Me", ["Flume"], [("Disclosure", flume)])
        # The dump has the same two in another order.
        _song(
            conn,
            "Swapped",
            ["Flume", "Disclosure"],
            [("Disclosure", flume), ("Flume", disclosure)],
        )
        _song(conn, "Sleepless", ["Flume"], [("Flume", flume)])
        _song(conn, "Latch", ["Disclosure"], [("Disclosure", disclosure)])
        # Spotify renamed the artist after the song was stored.
        _song(conn, "Stronger", ["Ye"], [("Kanye West", ye)])
        conn.execute(
            sa.text(
                "UPDATE connector_tracks SET raw_metadata = "
                """'{"artists": [{"id": "sp-ye", "name": "Kanye West"}]}' """
                "WHERE title = 'Stronger'"
            )
        )

    command.upgrade(cfg, _HEAD)

    with engine.connect() as conn:
        assert _links(conn) == {
            ("You & Me", "Disclosure"): (None, None),
            ("Swapped", "Disclosure"): ("Disclosure", None),
            ("Swapped", "Flume"): ("Flume", None),
            ("Sleepless", "Flume"): ("Flume", "Flume"),
            ("Latch", "Disclosure"): ("Disclosure", "Disclosure"),
            ("Stronger", "Kanye West"): ("Ye", "Kanye West"),
        }
    engine.dispose()
