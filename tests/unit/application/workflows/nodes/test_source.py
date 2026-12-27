"""Characterization tests for source nodes.

Locks down current behavior of playlist_source, source_liked_tracks,
and source_played_tracks before workflow cleanup.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid7

import pytest
import structlog

from src.application.use_cases.create_canonical_playlist import (
    CreateCanonicalPlaylistResult,
)
from src.application.use_cases.get_liked_tracks import GetLikedTracksCommand
from src.application.use_cases.get_played_tracks import GetPlayedTracksCommand
from src.application.use_cases.update_canonical_playlist import (
    UpdateCanonicalPlaylistResult,
)
from src.application.workflows.nodes.config_fields import apply_declared_defaults
from src.application.workflows.nodes.source import (
    _build_source_tracklist,
    playlist_source,
    source_liked_tracks,
    source_played_tracks,
)
from src.domain.entities.track import ArtistCredit, Track, TrackList
from tests.fixtures import (
    TEST_USER_ID,
    make_connector_playlist,
    make_connector_playlist_item,
    make_mock_uow_with_connector,
)

_PLAYLIST_ID = str(uuid7())


@pytest.fixture
def sample_tracks():
    """Tracks with IDs for source mapping."""
    return [
        Track(
            title="Song A",
            artists=[ArtistCredit(credited_name="Artist 1")],
            user_id=TEST_USER_ID,
        ),
        Track(
            title="Song B",
            artists=[ArtistCredit(credited_name="Artist 2")],
            user_id=TEST_USER_ID,
        ),
    ]


@pytest.fixture
def mock_workflow_context(sample_tracks):
    """Build a mock workflow context dict that playlist_source expects."""
    playlist = MagicMock()
    playlist.id = "pl-1"
    playlist.name = "Test Playlist"
    playlist.tracks = sample_tracks

    read_result = MagicMock()
    read_result.playlist = playlist

    wf_ctx = AsyncMock()
    wf_ctx.execute_use_case = AsyncMock(return_value=read_result)
    wf_ctx.use_cases = MagicMock()

    return {
        "workflow_context": wf_ctx,
    }


class TestBuildSourceTracklist:
    """Tests for _build_source_tracklist helper."""

    def test_builds_tracklist_with_source_metadata(self, sample_tracks):
        """Helper builds TrackList with correct track_sources metadata."""
        result = _build_source_tracklist(
            sample_tracks, "My Playlist", "spotify", "sp-123"
        )

        assert isinstance(result, TrackList)
        assert len(result.tracks) == 2
        assert result.metadata["operation"] == "playlist_source"
        tid = sample_tracks[0].id
        assert tid in result.metadata["track_sources"]
        assert result.metadata["track_sources"][tid]["source"] == "spotify"
        assert result.metadata["track_sources"][tid]["source_id"] == "sp-123"
        assert result.metadata["track_sources"][tid]["playlist_name"] == "My Playlist"


class TestPlaylistSource:
    """Tests for playlist_source node."""

    async def test_canonical_read_returns_tracklist_with_sources(
        self, mock_workflow_context, sample_tracks
    ):
        """Canonical playlist read returns TrackList with track_sources metadata."""
        config = {"playlist_id": _PLAYLIST_ID}
        result = await playlist_source(mock_workflow_context, config)

        assert "tracklist" in result
        tl = result["tracklist"]
        assert isinstance(tl, TrackList)
        assert len(tl.tracks) == 2
        assert "track_sources" in tl.metadata
        assert tl.metadata["operation"] == "playlist_source"

        # Verify track source entries
        for track in sample_tracks:
            assert track.id in tl.metadata["track_sources"]
            src = tl.metadata["track_sources"][track.id]
            assert src["source"] == "canonical"

    async def test_missing_playlist_id_raises(self, mock_workflow_context):
        """Missing playlist_id raises ValueError."""
        with pytest.raises(ValueError, match="playlist_id"):
            await playlist_source(mock_workflow_context, {})

    async def test_empty_playlist_id_raises(self, mock_workflow_context):
        """Empty string playlist_id raises ValueError."""
        with pytest.raises(ValueError, match="playlist_id"):
            await playlist_source(mock_workflow_context, {"playlist_id": ""})


class TestSourceLikedTracks:
    """Tests for source_liked_tracks node."""

    async def test_delegates_to_use_case(self, sample_tracks):
        """source_liked_tracks builds its command from config and returns the use case's tracklist."""
        mock_result = MagicMock()
        mock_result.tracklist = TrackList(tracks=sample_tracks)
        mock_result.total_available = len(sample_tracks)
        mock_result.execution_time_ms = 42

        wf_ctx = AsyncMock()
        wf_ctx.user_id = "user-1"
        wf_ctx.use_cases = MagicMock()
        wf_ctx.execute_use_case = AsyncMock(return_value=mock_result)

        context = {"workflow_context": wf_ctx}
        config = {
            "limit": 50,
            "sort_by": "liked_at_desc",
            "connector_filter": "spotify",
        }

        result = await source_liked_tracks(context, config)

        assert result == {"tracklist": mock_result.tracklist}
        getter, command = wf_ctx.execute_use_case.call_args.args
        assert getter is wf_ctx.use_cases.get_liked_tracks_use_case
        assert isinstance(command, GetLikedTracksCommand)
        assert (
            command.user_id,
            command.limit,
            command.connector_filter,
            command.sort_by,
        ) == ("user-1", 50, "spotify", "liked_at_desc")

    async def test_passes_through_high_limits(self, sample_tracks):
        """User-specified limits pass through without clamping."""
        mock_result = MagicMock()
        mock_result.tracklist = TrackList(tracks=sample_tracks)
        mock_result.total_available = len(sample_tracks)
        mock_result.execution_time_ms = 10

        wf_ctx = AsyncMock()
        wf_ctx.execute_use_case = AsyncMock(return_value=mock_result)

        context = {"workflow_context": wf_ctx}
        # The executor applies declared defaults (sort_by) before a node runs.
        config = apply_declared_defaults("source.liked_tracks", {"limit": 50000})

        await source_liked_tracks(context, config)
        _, call_kwargs = wf_ctx.execute_use_case.call_args
        command = call_kwargs.get("command") or wf_ctx.execute_use_case.call_args[0][1]
        assert isinstance(command, GetLikedTracksCommand)
        assert command.limit == 50000


class TestSourcePlayedTracks:
    """Tests for source_played_tracks node."""

    async def test_delegates_to_use_case(self, sample_tracks):
        """source_played_tracks builds its command from config and returns the use case's tracklist."""
        mock_result = MagicMock()
        mock_result.tracklist = TrackList(tracks=sample_tracks)
        mock_result.total_available = len(sample_tracks)
        mock_result.execution_time_ms = 55

        wf_ctx = AsyncMock()
        wf_ctx.user_id = "user-1"
        wf_ctx.use_cases = MagicMock()
        wf_ctx.execute_use_case = AsyncMock(return_value=mock_result)

        context = {"workflow_context": wf_ctx}
        config = {"limit": 100, "days_back": 30, "sort_by": "played_at_desc"}

        result = await source_played_tracks(context, config)

        assert result == {"tracklist": mock_result.tracklist}
        getter, command = wf_ctx.execute_use_case.call_args.args
        assert getter is wf_ctx.use_cases.get_played_tracks_use_case
        assert isinstance(command, GetPlayedTracksCommand)
        assert (
            command.user_id,
            command.limit,
            command.days_back,
            command.connector_filter,
            command.sort_by,
        ) == ("user-1", 100, 30, None, "played_at_desc")


class TestPlaylistSourceConnector:
    """Tests for playlist_source connector branch (sync + upsert in one UoW)."""

    @pytest.fixture
    def connector_tracks(self):
        """Tracks returned by the canonical playlist after upsert."""
        return [
            Track(
                title="Connector Song A",
                artists=[ArtistCredit(credited_name="Art 1")],
                user_id=TEST_USER_ID,
            ),
            Track(
                title="Connector Song B",
                artists=[ArtistCredit(credited_name="Art 2")],
                user_id=TEST_USER_ID,
            ),
        ]

    @pytest.fixture
    def connector_context(self):
        """Build mock context where execute_service calls the closure with a mock UoW."""
        mockuow, connector = make_mock_uow_with_connector()
        connector.parse_playlist_identifier.side_effect = lambda raw: raw.rpartition(
            "/"
        )[2]
        wf_ctx = AsyncMock()
        wf_ctx.use_cases = MagicMock()
        wf_ctx.user_id = "workflow-owner"

        async def _call_service(fn):
            return await fn(mockuow)

        wf_ctx.execute_service = AsyncMock(side_effect=_call_service)
        return {"workflow_context": wf_ctx}, mockuow

    def _make_upsert_result(self, tracks, *, is_create: bool):
        """Build a mock result matching Create or Update result type."""
        playlist = MagicMock()
        playlist.id = "canonical-1"
        playlist.name = "Spotify Favorites"
        playlist.tracks = tracks

        result = MagicMock(
            spec=CreateCanonicalPlaylistResult
            if is_create
            else UpdateCanonicalPlaylistResult,
        )
        result.playlist = playlist
        return result

    def _make_connector_playlist(self, *, empty: bool = False):
        """Build a ConnectorPlaylist with or without items."""
        if empty:
            return make_connector_playlist(
                items=[], connector_name="spotify", name="Empty PL"
            )
        items = [
            make_connector_playlist_item("track-a", position=0),
            make_connector_playlist_item("track-b", position=1),
        ]
        return make_connector_playlist(
            items=items, connector_name="spotify", name="Spotify Favorites"
        )

    @pytest.mark.parametrize(
        ("is_create", "expected_action"),
        [(True, "created"), (False, "updated")],
        ids=["first_run_creates", "subsequent_run_updates"],
    )
    async def test_connector_upserts_canonical_playlist(
        self, connector_context, connector_tracks, is_create, expected_action
    ):
        """Connector branch syncs + upserts in a single execute_service call."""
        context, uow = connector_context
        cp = self._make_connector_playlist()
        upsert_result = self._make_upsert_result(connector_tracks, is_create=is_create)

        with (
            patch(
                "src.application.workflows.nodes.source.sync_connector_playlist",
                new_callable=AsyncMock,
                return_value=cp,
            ) as mock_sync,
            patch(
                "src.application.workflows.nodes.source.upsert_canonical_playlist",
                new_callable=AsyncMock,
                return_value=upsert_result,
            ) as mock_upsert,
            structlog.testing.capture_logs() as captured,
        ):
            result = await playlist_source(
                context,
                {
                    "playlist_id": "https://open.example/playlist/sp-abc",
                    "connector": "spotify",
                },
            )

        mock_sync.assert_awaited_once_with(
            "spotify", "sp-abc", uow, user_id="workflow-owner"
        )
        mock_upsert.assert_awaited_once()
        call_args = mock_upsert.call_args
        assert call_args.args[:4] == (cp, "spotify", "sp-abc", uow)

        tl = result["tracklist"]
        assert [t.title for t in tl.tracks] == ["Connector Song A", "Connector Song B"]
        [complete] = [e for e in captured if e["event"] == "playlist_source complete"]
        assert complete["action"] == expected_action

    async def test_preview_context_still_materializes_canonical_rows(
        self, connector_context, connector_tracks
    ):
        """``dry_run`` skips destinations only: downstream nodes re-query
        tracks by id, so a preview must still commit canonical rows (see
        workflow_preview.py)."""
        context, uow = connector_context
        context["dry_run"] = True
        cp = self._make_connector_playlist()
        upsert_result = self._make_upsert_result(connector_tracks, is_create=True)

        with (
            patch(
                "src.application.workflows.nodes.source.sync_connector_playlist",
                new_callable=AsyncMock,
                return_value=cp,
            ),
            patch(
                "src.application.workflows.nodes.source.upsert_canonical_playlist",
                new_callable=AsyncMock,
                return_value=upsert_result,
            ) as mock_upsert,
        ):
            _ = await playlist_source(
                context,
                {"playlist_id": "sp-abc", "connector": "spotify"},
            )

        mock_upsert.assert_awaited_once()
        assert mock_upsert.call_args.args[:4] == (cp, "spotify", "sp-abc", uow)

    async def test_connector_empty_playlist_returns_empty_tracklist(
        self, connector_context
    ):
        """Empty connector playlist returns empty TrackList without calling upsert."""
        context, uow = connector_context
        empty_cp = self._make_connector_playlist(empty=True)

        with (
            patch(
                "src.application.workflows.nodes.source.sync_connector_playlist",
                new_callable=AsyncMock,
                return_value=empty_cp,
            ),
            patch(
                "src.application.workflows.nodes.source.upsert_canonical_playlist",
                new_callable=AsyncMock,
            ) as mock_upsert,
        ):
            result = await playlist_source(
                context,
                {"playlist_id": "sp-abc", "connector": "spotify"},
            )

        mock_upsert.assert_not_awaited()
        tl = result["tracklist"]
        assert isinstance(tl, TrackList)
        assert len(tl.tracks) == 0

    async def test_connector_fetch_error_propagates(self, connector_context):
        """External service failure propagates as-is (not swallowed)."""
        context, uow = connector_context

        with patch(
            "src.application.workflows.nodes.source.sync_connector_playlist",
            new_callable=AsyncMock,
            side_effect=ConnectionError("Spotify API down"),
        ):
            with pytest.raises(ConnectionError, match="Spotify API down"):
                await playlist_source(
                    context,
                    {"playlist_id": "sp-abc", "connector": "spotify"},
                )

    async def test_connector_tracklist_has_connector_source_metadata(
        self, connector_context, connector_tracks
    ):
        """Source metadata uses connector name, not 'canonical'."""
        context, uow = connector_context
        cp = self._make_connector_playlist()
        upsert_result = self._make_upsert_result(connector_tracks, is_create=True)

        with (
            patch(
                "src.application.workflows.nodes.source.sync_connector_playlist",
                new_callable=AsyncMock,
                return_value=cp,
            ),
            patch(
                "src.application.workflows.nodes.source.upsert_canonical_playlist",
                new_callable=AsyncMock,
                return_value=upsert_result,
            ),
        ):
            result = await playlist_source(
                context,
                {"playlist_id": "sp-abc", "connector": "spotify"},
            )

        tl = result["tracklist"]
        for track in connector_tracks:
            src = tl.metadata["track_sources"][track.id]
            assert src["source"] == "spotify"
            assert src["source_id"] == "sp-abc"
            assert src["playlist_name"] == "Spotify Favorites"
