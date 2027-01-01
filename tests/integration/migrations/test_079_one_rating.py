"""Migration 079 on likes, every rating and saved workflows, up, down and up.

Marked ``slow``: spins a dedicated container and runs the chain to 078 first.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
import json
import uuid

import pytest
import sqlalchemy as sa

from alembic import command
from tests.fixtures.alembic_env import alembic_config

_PRE = "078_album_facts"
_HEAD = "079_one_rating"
_EARLY = datetime(2019, 5, 1, tzinfo=UTC)
_LIKED = datetime(2021, 5, 1, tzinfo=UTC)
_LATE = datetime(2024, 5, 1, tzinfo=UTC)

pytestmark = pytest.mark.slow

type Rating = tuple[str, str, datetime]


class _Rows:
    """Rows as the release before this migration stores them."""

    def __init__(self, engine: sa.Engine) -> None:
        self.engine = engine
        command.upgrade(alembic_config(), _PRE)

    def _insert(self, table: str, **columns: object) -> uuid.UUID:
        now = datetime.now(UTC)
        columns = {
            "id": uuid.uuid7(),
            "created_at": now,
            "updated_at": now,
            **columns,
        }
        with self.engine.begin() as conn:
            conn.execute(sa.insert(sa.table(table, *map(sa.column, columns))), columns)
        return columns["id"]

    def song(
        self,
        title: str,
        *,
        rated: Rating | None = None,
        user_id: str = "u1",
        sent: str | None = None,
        **likes: datetime | None,
    ) -> None:
        """One import stores its likes at once. ``sent`` is the service of a later one."""
        imported_at = datetime.now(UTC)
        artists = json.dumps({"names": ["Caribou"]})
        song = self._insert(
            "tracks", user_id=user_id, title=title, artists=artists, version=1
        )
        for service, liked_at in likes.items():
            self._insert(
                "track_likes",
                user_id=user_id,
                track_id=song,
                service=service,
                liked_at=liked_at,
                created_at=datetime.now(UTC) if service == sent else imported_at,
            )
        if rated:
            state, source, preferred_at = rated
            self._insert(
                "track_preferences",
                user_id=user_id,
                track_id=song,
                state=state,
                source=source,
                preferred_at=preferred_at,
            )

    def workflow(self, *tasks: dict[str, object]) -> None:
        definition = json.dumps({"id": "w", "name": "W", "tasks": tasks})
        workflow = self._insert(
            "workflows",
            user_id="u1",
            name="W",
            definition=definition,
            definition_version=1,
        )
        self._insert(
            "workflow_versions", workflow_id=workflow, version=1, definition=definition
        )
        self._insert(
            "workflow_runs",
            workflow_id=workflow,
            status="completed",
            definition_snapshot=definition,
            definition_version=1,
        )

    def _all(self, query: str) -> list[tuple]:
        with self.engine.connect() as conn:
            return [tuple(row) for row in conn.execute(sa.text(query))]

    def ratings(self) -> dict[str, Rating]:
        rows = self._all(
            "SELECT t.title, p.state, p.source, p.preferred_at"
            " FROM track_preferences p JOIN tracks t ON t.id = p.track_id"
        )
        return {title: (state, source, at) for title, state, source, at in rows}

    def events(self) -> set[tuple]:
        return set(
            self._all(
                "SELECT t.title, e.old_state, e.new_state, e.source, e.preferred_at"
                " FROM track_preference_events e JOIN tracks t ON t.id = e.track_id"
            )
        )

    def likes(self) -> set[tuple[str, str]]:
        return set(
            self._all(
                "SELECT t.title, l.service"
                " FROM track_likes l JOIN tracks t ON t.id = l.track_id"
            )
        )

    def tasks(self, table: str, column: str = "definition") -> list[dict]:
        stored = sa.select(sa.column(column)).select_from(sa.table(table))
        with self.engine.connect() as conn:
            definition = conn.scalar(stored)
        return definition["tasks"]


@pytest.fixture
def rows(migration_db: str) -> Iterator[_Rows]:
    engine = sa.create_engine(migration_db)
    yield _Rows(engine)
    engine.dispose()


def test_a_liked_song_becomes_at_least_yah(rows: _Rows) -> None:
    by_hand = ("manual", _LATE)
    rows.song("unrated", spotify=_LIKED, mixd=_EARLY)
    rows.song("another user's", user_id="u2", apple=_LIKED)
    rows.song("no date", apple=None)
    rows.song("hmm", rated=("hmm", *by_hand), mixd=_LIKED)
    rows.song("yah", rated=("yah", *by_hand), mixd=_LIKED)
    rows.song("star", rated=("star", *by_hand), spotify=_LIKED, mixd=_LIKED)
    rows.song("nah after", rated=("nah", *by_hand), spotify=_LIKED, mixd=_LIKED)
    rows.song("nah before", rated=("nah", "manual", _EARLY), spotify=_LIKED)
    rows.song(
        "nah by a playlist", rated=("nah", "playlist_assignment", _LATE), mixd=_LIKED
    )
    rows.song("loved on Last.fm only", lastfm=_LIKED)
    rows.song("only a heart", apple=_LIKED, mixd=_LIKED)
    rows.song("sent to Apple", apple=_LIKED, mixd=_LIKED, sent="apple")
    rows.song("not liked", rated=("hmm", *by_hand))

    command.upgrade(alembic_config(), _HEAD)

    ratings = rows.ratings()
    from_the_like = ("yah", "service_import", _LIKED)
    assert ratings.pop("no date")[:2] == ("yah", "service_import")
    assert ratings == {
        "unrated": ("yah", "service_import", _EARLY),
        "another user's": from_the_like,
        "hmm": from_the_like,
        "yah": ("yah", *by_hand),
        "star": ("star", *by_hand),
        "nah after": ("nah", *by_hand),
        "nah before": ("nah", "manual", _EARLY),
        "only a heart": from_the_like,
        "sent to Apple": from_the_like,
        "nah by a playlist": from_the_like,
        "not liked": ("hmm", *by_hand),
    }
    changes = {(title, old, new) for title, old, new, _, _ in rows.events()}
    assert changes == {
        ("unrated", None, "yah"),
        ("another user's", None, "yah"),
        ("no date", None, "yah"),
        ("hmm", "hmm", "yah"),
        ("only a heart", None, "yah"),
        ("sent to Apple", None, "yah"),
        ("nah by a playlist", "nah", "yah"),
    }
    assert ("hmm", "hmm", "yah", "service_import", _LIKED) in rows.events()
    assert rows.likes() == {
        ("unrated", "spotify"),
        ("another user's", "apple"),
        ("no date", "apple"),
        ("star", "spotify"),
        ("nah after", "spotify"),
        ("nah before", "spotify"),
        # Imported once, and gone at Spotify since. No export may like them there again.
        ("hmm", "spotify"),
        ("yah", "spotify"),
        ("nah by a playlist", "spotify"),
        ("sent to Apple", "spotify"),
        ("sent to Apple", "apple"),
        ("only a heart", "apple"),
        ("loved on Last.fm only", "lastfm"),
    }
    with rows.engine.connect() as conn:
        marked = conn.scalar(sa.text("SELECT count(removal_asked_at) FROM track_likes"))
    assert marked == 0


def test_a_stored_like_without_a_date_gets_the_one_of_its_row(rows: _Rows) -> None:
    """Else the next import would take it back from a song that is a Nah since."""
    before = datetime.now(UTC)
    rows.song("undated", rated=("nah", "manual", _LATE), lastfm=None)

    command.upgrade(alembic_config(), _HEAD)

    [(liked_at,)] = rows._all("SELECT liked_at FROM track_likes")
    assert before <= liked_at <= datetime.now(UTC)


def test_down_makes_likes_again_and_up_ends_them(rows: _Rows) -> None:
    rows.song("liked", spotify=_LIKED, mixd=_LIKED)
    rows.song("star", rated=("star", "manual", _LATE))
    rows.song("later a skip", rated=("hmm", "manual", _LATE))
    cfg = alembic_config()
    command.upgrade(cfg, _HEAD)
    with rows.engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE track_preferences SET state = 'skip' WHERE state = 'hmm'")
        )
        conn.execute(sa.text("UPDATE track_likes SET removal_asked_at = now()"))
    rows.song("taken back", rated=("skip", "manual", _LATE), lastfm=_LIKED)
    with rows.engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE track_likes SET taken_back_at = now() WHERE service = 'lastfm'"
            )
        )

    command.downgrade(cfg, _PRE)

    assert rows.likes() == {
        ("liked", "spotify"),
        ("liked", "mixd"),
        ("star", "mixd"),
    }
    assert {t: state for t, (state, _, _) in rows.ratings().items()} == {
        "liked": "yah",
        "star": "star",
        "later a skip": "nah",
        "taken back": "nah",
    }

    command.upgrade(cfg, _HEAD)

    assert rows.likes() == {("liked", "spotify")}
    assert rows.ratings()["star"] == ("star", "manual", _LATE)
    assert rows.ratings()["liked"] == ("yah", "service_import", _LIKED)


_LIKES_SOURCE = {
    "id": "liked",
    "type": "source.liked_tracks",
    "config": {"limit": 50, "connector_filter": "spotify", "sort_by": "liked_at_asc"},
    "upstream": [],
}
_BARE_SOURCE = {"id": "bare", "type": "source.liked_tracks", "upstream": []}
_STAR_SOURCE = {
    "id": "stars",
    "type": "source.preferred_tracks",
    "config": {"state": "star", "limit": 5},
}
_FILTER = {
    "id": "f",
    "type": "filter.by_liked_status",
    "config": {"service": "spotify"},
    "upstream": ["liked", "stars"],
}


def test_saved_workflows_start_from_ratings(rows: _Rows) -> None:
    before = [_LIKES_SOURCE, _FILTER, _STAR_SOURCE, _BARE_SOURCE]
    rows.workflow(*before)
    after = [
        _LIKES_SOURCE
        | {
            "type": "source.preferred_tracks",
            "config": {
                "limit": 50,
                "states": ["yah", "star"],
                "sort_by": "rated_at_asc",
            },
        },
        _FILTER,
        _STAR_SOURCE
        | {"config": {"states": ["star"], "limit": 5, "sort_by": "played_at_desc"}},
        _BARE_SOURCE
        | {"type": "source.preferred_tracks", "config": {"states": ["yah", "star"]}},
    ]
    cfg = alembic_config()

    command.upgrade(cfg, _HEAD)

    assert rows.tasks("workflows") == after
    assert rows.tasks("workflow_versions") == after
    assert rows.tasks("workflow_runs", "definition_snapshot") == before

    command.downgrade(cfg, _PRE)

    likes_source = _LIKES_SOURCE | {"config": {"limit": 50, "sort_by": "liked_at_asc"}}
    assert rows.tasks("workflows") == [
        likes_source,
        _FILTER,
        _STAR_SOURCE,
        _BARE_SOURCE | {"config": {}},
    ]

    command.upgrade(cfg, _HEAD)

    assert rows.tasks("workflow_versions") == after
