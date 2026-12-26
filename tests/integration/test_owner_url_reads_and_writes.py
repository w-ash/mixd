"""CLI reads and scripts on a connection that the row-level policies do not limit.

These are for a deployment that has only the owner's URL.
"""

from collections.abc import Iterator
from uuid import UUID, uuid7

import psycopg
import pytest

from scripts import debug_track_matching
from src.config.settings import settings
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.connectors.lastfm import LastFMConnector
from src.infrastructure.connectors.lastfm.conversions import LastFMTrackInfo
from src.infrastructure.persistence.database.db_connection import reset_engine_cache
from src.interface.cli.completions import complete_workflow_id
from tests.fixtures.root_logging import root_logging_unchanged


@pytest.fixture
def owner(
    owner_url: str, _session_hooks: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[psycopg.Connection]:
    """Point the app at the owner's URL, and give the test its own connection."""
    monkeypatch.setenv("DATABASE_URL", owner_url)
    reset_engine_cache()
    with psycopg.connect(
        owner_url.replace("+psycopg", ""), autocommit=True
    ) as connection:
        yield connection
        connection.execute("TRUNCATE tracks, connector_tracks, workflows CASCADE")
    reset_engine_cache()


def test_completion_leaves_out_another_users_workflows(
    owner: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings.cli, "user_id", "alice")
    for user_id, name in [("alice", "Alice mix"), ("bob", "Bob mix")]:
        owner.execute(
            "INSERT INTO workflows (id, user_id, name, definition, "
            "definition_version, created_at, updated_at) "
            "VALUES (%s, %s, %s, '{}', 1, now(), now())",
            (uuid7(), user_id, name),
        )

    assert [name for _, name in complete_workflow_id("")] == ["Alice mix"]


class TestDebugTrackMatching:
    @pytest.fixture
    def track_id(
        self, owner: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
    ) -> UUID:
        """A track with no Last.fm mapping, which Last.fm matches exactly."""
        track_id = uuid7()
        owner.execute(
            "INSERT INTO tracks (id, user_id, title, artists, duration_ms, version, "
            "created_at, updated_at) VALUES (%s, 'alice', 'Song', "
            '\'{"names": ["Artist"]}\', 200000, 1, now(), now())',
            (track_id,),
        )

        async def _exact_match(
            _self: LastFMConnector, **_: object
        ) -> BatchAnswers[UUID, LastFMTrackInfo]:
            return BatchAnswers({
                track_id: LastFMTrackInfo(
                    lastfm_title="Song",
                    lastfm_artist_name="Artist",
                    lastfm_url="https://www.last.fm/music/Artist/_/Song",
                    lastfm_duration=200000,
                )
            })

        monkeypatch.setattr(LastFMConnector, "get_track_info_batch", _exact_match)
        return track_id

    @pytest.mark.parametrize(("apply", "saved"), [(False, 0), (True, 1)])
    def test_saves_the_mapping_only_with_apply(
        self, owner: psycopg.Connection, track_id: UUID, apply: bool, saved: int
    ) -> None:
        with root_logging_unchanged():
            debug_track_matching.main(
                track_id, user="alice", connector="lastfm", apply=apply
            )

        count = owner.execute(
            "SELECT count(*) FROM track_mappings WHERE track_id = %s", (track_id,)
        ).fetchone()
        assert count == (saved,)

    def test_a_song_that_waits_is_no_miss(
        self,
        track_id: UUID,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        asked: list[object] = []

        async def _not_there(
            _self: LastFMConnector, **request: object
        ) -> BatchAnswers[UUID, LastFMTrackInfo]:
            asked.append(request)
            return BatchAnswers()

        monkeypatch.setattr(LastFMConnector, "get_track_info_batch", _not_there)
        with root_logging_unchanged():
            for _ in range(2):
                capsys.readouterr()
                debug_track_matching.main(
                    track_id, user="alice", connector="lastfm", apply=True
                )

        said = " ".join(capsys.readouterr().out.split())
        assert len(asked) == 1
        assert "lastfm did not have this song" in said
        assert "asks again on 20" in said
        assert "No identity mappings found" not in said
