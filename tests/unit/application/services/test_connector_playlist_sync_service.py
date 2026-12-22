"""Unit tests for the connector playlist cache service.

The cache may answer only with tracks that are known and dated. Tracks that a
service withholds are a failure, never an empty playlist.
"""

import pytest

from src.application.services.connector_playlist_sync_service import (
    get_current_connector_playlists,
    sync_connector_playlist,
)
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import PlaylistTracksUnavailableError
from tests.fixtures import (
    make_connector_playlist,
    make_connector_playlist_item,
    make_mock_uow_with_connector,
)


def _playlist(identifier: str = "sp1", *track_ids: str, **kwargs):
    return make_connector_playlist(
        [make_connector_playlist_item(t, i) for i, t in enumerate(track_ids)],
        **{
            "connector_playlist_identifier": identifier,
            "name": f"Mix {identifier}",
            "snapshot_id": "snap",
            **kwargs,
        },
    )


def _uow(*fetched, cached=()):
    """The service returns ``fetched``; the cache holds ``cached``."""
    uow, connector = make_mock_uow_with_connector()
    by_id = {cp.connector_playlist_identifier: cp for cp in fetched}
    connector.get_playlist.side_effect = lambda cid, **_: by_id[cid]
    repo = uow.get_connector_playlist_repository()
    repo.find_by_identifiers.return_value = list(cached)
    repo.upsert_model.side_effect = lambda cp, **_: cp
    return uow, connector, repo


async def _current(uow, *identifiers: str):
    return await get_current_connector_playlists(
        "spotify",
        [ConnectorPlaylistIdentifier(i) for i in identifiers],
        uow,
        user_id="alice",
    )


class TestCacheHit:
    async def test_an_empty_playlist_is_a_hit(self) -> None:
        empty = _playlist()
        uow, connector, _ = _uow(cached=[empty])

        found, failures = await _current(uow, "sp1")

        assert (found, failures) == ({"sp1": empty}, [])
        connector.get_playlist.assert_not_called()

    @pytest.mark.parametrize(
        "stale", [{"tracks_known": False}, {"snapshot_id": None}], ids=str
    )
    async def test_unknown_or_undated_tracks_are_a_miss(self, stale) -> None:
        fetched = _playlist("sp1", "t1")
        uow, _, _ = _uow(fetched, cached=[_playlist(**stale)])

        found, _ = await _current(uow, "sp1")

        assert found["sp1"].track_ids == ["t1"]


class TestWithheldTracks:
    async def test_a_batch_reports_them_as_a_failure(self) -> None:
        """An import of the same answer must not succeed with no tracks."""
        withheld = _playlist("sp1", tracks_known=False)
        uow, _, repo = _uow(withheld, _playlist("sp2", "t1"))

        found, [failure] = await _current(uow, "sp1", "sp2")

        assert list(found) == ["sp2"]
        assert failure.connector_playlist_identifier == "sp1"
        assert isinstance(failure.error, PlaylistTracksUnavailableError)
        # The metadata is still worth caching.
        assert [c.args[0].name for c in repo.upsert_model.await_args_list] == [
            "Mix sp1",
            "Mix sp2",
        ]

    async def test_a_sync_stops(self) -> None:
        """A pull would empty the user's playlist, and a push would double it."""
        uow, _, _ = _uow(_playlist(tracks_known=False))

        with pytest.raises(PlaylistTracksUnavailableError, match="Mix sp1"):
            await sync_connector_playlist(
                "spotify", ConnectorPlaylistIdentifier("sp1"), uow, user_id="alice"
            )


async def test_rows_are_written_in_one_order_and_returned_as_asked() -> None:
    """Two users' batches that lock shared rows in different orders deadlock."""
    uow, _, repo = _uow(_playlist("b", "t1"), _playlist("a", "t1"))

    found, _ = await _current(uow, "b", "a")

    written = [
        c.args[0].connector_playlist_identifier
        for c in repo.upsert_model.await_args_list
    ]
    assert written == ["a", "b"]
    assert list(found) == ["b", "a"]
