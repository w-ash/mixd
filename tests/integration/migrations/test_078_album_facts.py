"""Migration 078 on a filled library: the album columns, and who is asked again.

Marked ``slow``: spins a dedicated container and runs the chain to the revision
before it first.
"""

from datetime import UTC, datetime
import json
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "077_playlist_cover_and_count"
_HEAD = "078_album_facts"

pytestmark = pytest.mark.slow

# What each stored payload becomes: format, release date, covers.
_SHAPES: dict[str, tuple[dict[str, object], tuple]] = {
    "spotify": (
        {
            "album_type": "Album",
            "release_date": "1997-05-21",
            "images": [
                {"url": "https://img/640", "width": 640, "height": 640},
                {"url": "", "width": 300},
                {"url": "https://img/any", "width": None},
                "https://img/64",
            ],
        },
        (
            "album",
            "1997-05-21",
            [
                {"url": "https://img/640", "width": 640},
                {"url": "https://img/any", "width": None},
            ],
        ),
    ),
    "a year, an empty list": (
        {"album_type": "", "release_date": "1997", "images": []},
        (None, "1997", None),
    ),
    "a broken date": ({"release_date": "0000", "images": None}, (None, "0000", None)),
    "a date that is a number": ({"release_date": 1997, "images": "x"}, (None,) * 3),
    "tidal": (
        {"album_type": "ep", "release_date": "1991-04"},
        ("ep", "1991-04", None),
    ),
    "no keys": ({}, (None, None, None)),
}


class _Rows:
    """Rows as the release before this migration stores them."""

    def __init__(self, engine: sa.Engine) -> None:
        self.engine = engine

    def _insert(self, table: str, **columns: object) -> uuid.UUID:
        now = datetime.now(UTC)
        columns = {
            "id": uuid.uuid7(),
            "created_at": now,
            "updated_at": now,
            **columns,
        }
        with self.engine.begin() as conn:
            _ = conn.execute(
                sa.insert(sa.table(table, *map(sa.column, columns))), columns
            )
        return columns["id"]

    def edition(
        self,
        service: str,
        identifier: str,
        *,
        barcode: str | None = None,
        payload: dict[str, object] | None = None,
    ) -> uuid.UUID:
        return self._insert(
            "connector_albums",
            connector_name=service,
            connector_album_identifier=identifier,
            title="Swim",
            barcode=barcode,
            raw_metadata=json.dumps(payload or {}),
        )

    def album(
        self,
        name: str,
        *editions: uuid.UUID,
        user_id: str = "u1",
        enriched_at: str | None = "2026-12-01",
    ) -> uuid.UUID:
        """An album that the services answered for, on these editions."""
        album = self._insert(
            "albums",
            user_id=user_id,
            title=name,
            is_various=False,
            secondary_types=[],
            enriched_at=enriched_at,
        )
        for edition in editions:
            _ = self._insert(
                "album_mappings",
                user_id=user_id,
                album_id=album,
                connector_album_id=edition,
                connector_name="spotify",
                match_method="direct",
                confidence=100,
                origin="automatic",
                is_primary=False,
            )
        return album

    def song(self, album: uuid.UUID, edition: uuid.UUID) -> None:
        """A song of the album that Apple has on another of its albums."""
        artists = json.dumps({"names": ["Caribou"]})
        track = self._insert(
            "tracks",
            user_id="u1",
            title="Sun",
            artists=artists,
            album_id=album,
            version=1,
        )
        song = self._insert(
            "connector_tracks",
            connector_name="apple",
            connector_track_identifier="s1",
            title="Sun",
            artists=artists,
            raw_metadata="{}",
            last_updated="2026-12-01",
            connector_album_id=edition,
        )
        _ = self._insert(
            "track_mappings",
            user_id="u1",
            track_id=track,
            connector_track_id=song,
            connector_name="apple",
            match_method="direct",
            confidence=100,
            origin="automatic",
            is_primary=True,
        )

    def facts(self) -> dict[str, tuple]:
        query = (
            "SELECT connector_album_identifier, format, release_date, covers"
            " FROM connector_albums"
        )
        with self.engine.connect() as conn:
            return {key: tuple(rest) for key, *rest in conn.execute(sa.text(query))}

    def asked_again(self) -> set[str]:
        """The albums whose mark this release doesn't count."""
        with self.engine.connect() as conn:
            query = (
                "SELECT title FROM albums"
                " WHERE enriched_at IS NULL OR lookup_version IS DISTINCT FROM 1"
            )
            return set(conn.execute(sa.text(query)).scalars())


def test_the_columns_are_filled_and_the_right_albums_are_asked_again(
    migration_db: str,
) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, _PRE)
    engine = sa.create_engine(migration_db)
    rows = _Rows(engine)
    stored = {
        name: rows.edition("spotify", name, payload=payload)
        for name, (payload, _) in _SHAPES.items()
    }
    _ = rows.album("read, and alone", *stored.values())
    _ = rows.album("on an unread Apple edition", rows.edition("apple", "a1"))
    _ = rows.album("never looked up", rows.edition("spotify", "s0"), enriched_at=None)
    with_song = rows.album("a song on an unread one", rows.edition("spotify", "s3"))
    rows.song(with_song, rows.edition("apple", "a3"))
    shared = rows.edition("spotify", "s4", barcode="4")
    _ = rows.album("one barcode", shared)
    _ = rows.album("the same barcode", rows.edition("tidal", "t4", barcode="4"))
    _ = rows.album("another user's", shared, user_id="u2")
    twins = [rows.edition("spotify", i, barcode="5") for i in ("s5", "s6")]
    _ = rows.album("one album on both", *twins)

    command.upgrade(cfg, _HEAD)

    filled = {name: facts for name, (_, facts) in _SHAPES.items()}
    assert {name: rows.facts()[name] for name in _SHAPES} == filled
    asked_again = {
        "never looked up",
        "on an unread Apple edition",
        "a song on an unread one",
        "one barcode",
        "the same barcode",
    }
    assert rows.asked_again() == asked_again

    # The older release still looks albums up, and it doesn't know the columns.
    late = rows.edition("spotify", "late", payload={"album_type": "single"})
    _ = rows.album("late", late)
    with engine.begin() as conn:
        _ = conn.execute(
            sa.text(
                "UPDATE albums SET enriched_at = now() WHERE title = 'never looked up'"
            )
        )
    assert rows.facts()["late"] == (None, None, None)
    assert rows.asked_again() == {*asked_again, "late"}

    # This one reads whole albums from Apple too.
    read = rows.edition("apple", "read", barcode="6", payload={"upc": "6"})
    _ = rows.album("read at Apple", read)
    with engine.begin() as conn:
        _ = conn.execute(
            sa.text(
                "UPDATE albums SET lookup_version = 1 WHERE title = 'read at Apple'"
            )
        )

    command.downgrade(cfg, _PRE)
    command.upgrade(cfg, _HEAD)

    after = rows.facts()
    assert {name: after[name] for name in _SHAPES} == filled
    # Spotify's payload has what the downgrade dropped. Apple is asked again.
    assert after["late"] == ("single", None, None)
    assert rows.asked_again() == {*asked_again, "read at Apple"} - {"never looked up"}
    engine.dispose()
