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
_IDS = {
    name: f"sp-{name}"
    for name in (
        *("Disclosure", "Flume", "Ye", "Jagwar Ma", "Tom Vek", "Anna Prior"),
        "Lum",
    )
}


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


def _map(
    conn: sa.Connection, artist: uuid.UUID, connector: str, identifier: str, name: str
) -> uuid.UUID:
    """Map a service's artist record to a canonical artist, and return the record."""
    record = _insert(
        conn,
        "connector_artists",
        connector_name=connector,
        connector_artist_identifier=identifier,
        name=name,
        raw_metadata={},
        last_updated=sa.func.now(),
    )
    _insert(
        conn,
        "artist_mappings",
        user_id="default",
        artist_id=artist,
        connector_artist_id=record,
        connector_name=connector,
        match_method="direct",
        confidence=100,
        origin="automatic",
        is_primary=True,
    )
    return record


def _service_artist(
    conn: sa.Connection, name: str, canonical: str, *, musicbrainz: str | None = None
) -> tuple:
    """Spotify's artist, and the canonical one minted for it.

    ``musicbrainz`` is the name of the artist that a lookup found for it.
    """
    known = (
        {"mbid": f"mb-{musicbrainz}", "kind": "group", "enriched_at": sa.func.now()}
        if musicbrainz
        else {}
    )
    artist = _insert(conn, "artists", user_id="default", name=canonical, **known)
    if musicbrainz:
        _map(conn, artist, "musicbrainz", f"mb-{musicbrainz}", musicbrainz)
    return _map(conn, artist, "spotify", _IDS[name], name), artist


def _album(conn: sa.Connection, title: str, credit: str, artist: uuid.UUID) -> None:
    """An album whose only credit links a name to an artist."""
    album = _insert(
        conn,
        "albums",
        user_id="default",
        title=title,
        is_various=False,
        secondary_types=[],
    )
    _insert(
        conn,
        "album_artists",
        user_id="default",
        album_id=album,
        artist_id=artist,
        position=0,
        credited_name=credit,
    )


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
        # The name is of two acts, and no service credits it.
        jagwar = _service_artist(conn, "Jagwar Ma", canonical="Jagwar Ma With Dreems")
        _song(conn, "Uncertainty", ["Jagwar Ma"], [("Jagwar Ma With Dreems", jagwar)])
        # The name contains the other artist's, and the dump has an id for it.
        lum = _service_artist(conn, "Lum", canonical="Lum")
        _song(conn, "Slow", ["Lum", "Flume"], [("Flume", lum), ("Lum", flume)])
        # The albums copied their links from the songs.
        _album(conn, "Remixes", "Disclosure", flume[1])
        _album(conn, "Skin", "Flume", flume[1])
        _album(conn, "Every Now & Then", "Jagwar Ma With Dreems", jagwar[1])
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
            ("Slow", "Flume"): ("Flume", None),
            ("Slow", "Lum"): ("Lum", None),
            ("Stronger", "Kanye West"): ("Ye", "Kanye West"),
            ("Uncertainty", "Jagwar Ma With Dreems"): ("Jagwar Ma", "Jagwar Ma"),
        }
        albums = conn.execute(
            sa.text(
                "SELECT al.title, a.name FROM albums al "
                "JOIN album_artists aa ON aa.album_id = al.id "
                "LEFT JOIN artists a ON a.id = aa.artist_id"
            )
        )
        assert dict(albums.all()) == {
            "Remixes": None,
            "Skin": "Flume",
            "Every Now & Then": "Jagwar Ma",
        }
    engine.dispose()


def test_an_identity_found_by_the_wrong_name_is_looked_up_again(migration_db):
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    with engine.begin() as conn:
        # Found by the wrong name, by the link of its Spotify page, and not at all.
        for name, wrong, musicbrainz in (
            ("Flume", "Disclosure", "Disclosure"),
            ("Anna Prior", "Tom Vek", "Anna Prior"),
            ("Ye", "Jagwar Ma", None),
        ):
            artist = _service_artist(
                conn, name, canonical=wrong, musicbrainz=musicbrainz
            )
            _song(conn, name, [name], [(wrong, artist)])
        conn.execute(sa.text("UPDATE artists SET enriched_at = now()"))

    command.upgrade(cfg, _HEAD)

    with engine.connect() as conn:
        artists = conn.execute(
            sa.text(
                "SELECT a.name, a.mbid, a.kind, a.enriched_at IS NOT NULL, "
                "(SELECT count(*) FROM artist_mappings m WHERE m.artist_id = a.id) "
                "FROM artists a ORDER BY a.name"
            )
        )
        assert [tuple(row) for row in artists] == [
            ("Anna Prior", "mb-Anna Prior", "group", True, 2),
            ("Flume", None, None, False, 1),
            ("Ye", None, None, False, 1),
        ]
    engine.dispose()
