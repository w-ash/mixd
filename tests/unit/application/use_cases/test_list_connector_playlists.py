"""Unit tests for ListConnectorPlaylistsUseCase.

The load-bearing properties are:
- cache-first: zero connector calls when cache is hot and force_refresh=False
- force_refresh, or an account never listed, replaces the user's listing
- import_status resolves correctly for linked vs not-linked playlists
- get_playlist_with_all_tracks is never touched during browse (metadata only)
- the connector_name command field flows to both
  cp_repo.list_summaries_by_connector and link_repo.list_by_user_connector
  (parameterisation sanity check)

The cache path reads summaries (metadata + item_count, no items), so the
fixtures below build ``ConnectorPlaylistSummary`` rows rather than full
playlists — only the listing that a refresh stores has whole ones.
"""

from unittest.mock import AsyncMock
from uuid import uuid7

import pytest

from src.application.connector_protocols import UserPlaylistsConnector
from src.application.use_cases.list_connector_playlists import (
    ListConnectorPlaylistsCommand,
    ListConnectorPlaylistsUseCase,
)
from src.domain.entities.playlist import ConnectorPlaylistSummary
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection
from tests.fixtures import (
    make_connector_playlist,
    make_mock_connector_provider,
    make_mock_uow,
)


def _cmd(
    user_id: str = "default",
    *,
    force_refresh: bool = False,
    connector_name: str = "spotify",
):
    """Helper — keeps tests readable while the extra connector_name field is mandatory."""
    return ListConnectorPlaylistsCommand(
        user_id=user_id, connector_name=connector_name, force_refresh=force_refresh
    )


def _cache_cp(
    name: str,
    identifier: str,
    *,
    snapshot: str | None = None,
    raw_metadata: dict[str, object] | None = None,
    item_count: int = 0,
) -> ConnectorPlaylistSummary:
    return ConnectorPlaylistSummary(
        id=uuid7(),
        connector_name="spotify",
        connector_playlist_identifier=identifier,
        name=name,
        snapshot_id=snapshot,
        raw_metadata=raw_metadata or {},
        item_count=item_count,
    )


def _link(identifier: str, *, user_id: str = "default"):
    return PlaylistLink(
        playlist_id=uuid7(),
        connector_name="spotify",
        connector_playlist_identifier=identifier,
        sync_direction=SyncDirection.PULL,
    )


def _uow_with_connector(fetch_result=None):
    """UoW whose service connector provider returns a mock Spotify connector."""
    connector = AsyncMock(spec=UserPlaylistsConnector)
    connector.fetch_user_playlists.return_value = fetch_result or []
    # The real `get_playlist_with_all_tracks` must NEVER be called during browse.
    # Attach it as an AsyncMock so the negative assertion in tests is meaningful.
    connector.get_playlist_with_all_tracks = AsyncMock()

    uow = make_mock_uow(connector_provider=make_mock_connector_provider(connector))
    return uow, connector


class TestCacheBehavior:
    async def test_cache_hit_avoids_connector(self) -> None:
        """A cached listing + force_refresh=False ⇒ zero connector calls."""
        cached = [_cache_cp("Chill Vibes", "s1"), _cache_cp("Workout", "s2")]
        uow, connector = _uow_with_connector(fetch_result=[])
        cp_repo = uow.get_connector_playlist_repository()
        cp_repo.has_user_listing.return_value = True
        cp_repo.list_summaries_by_connector.return_value = cached

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        connector.fetch_user_playlists.assert_not_called()
        # Belt-and-suspenders: the full-tracks path must never fire during browse.
        connector.get_playlist_with_all_tracks.assert_not_called()
        cp_repo.replace_user_listing.assert_not_called()
        assert result.from_cache is True
        assert [p.name for p in result.playlists] == ["Chill Vibes", "Workout"]

    @pytest.mark.parametrize(
        ("force_refresh", "has_listing"), [(True, True), (False, False)]
    )
    async def test_refresh_or_first_visit_replaces_the_users_listing(
        self, force_refresh: bool, has_listing: bool
    ) -> None:
        fetched = [
            make_connector_playlist(connector_playlist_identifier="s9", name="Fresh")
        ]
        uow, _ = _uow_with_connector(fetch_result=fetched)
        cp_repo = uow.get_connector_playlist_repository()
        cp_repo.has_user_listing.return_value = has_listing
        # Playlists known only by identifier do not count as a listing.
        cp_repo.list_summaries_by_connector.return_value = [_cache_cp("By link", "s1")]

        result = await ListConnectorPlaylistsUseCase().execute(
            _cmd("alice", force_refresh=force_refresh), uow
        )

        cp_repo.replace_user_listing.assert_awaited_once_with(
            "spotify", fetched, user_id="alice"
        )
        uow.commit.assert_awaited_once()
        assert result.from_cache is False


class TestImportStatus:
    async def test_linked_playlist_marked_imported(self) -> None:
        cached = [_cache_cp("A", "linked"), _cache_cp("B", "orphan")]
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = cached
        uow.get_playlist_link_repository().list_by_user_connector.return_value = [
            _link("linked")
        ]

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        statuses = {
            p.connector_playlist_identifier: p.import_status for p in result.playlists
        }
        assert statuses == {"linked": "imported", "orphan": "not_imported"}

    async def test_import_status_scoped_to_requesting_user(self) -> None:
        """Another user's link must not mark the playlist as imported for us."""
        cached = [_cache_cp("A", "linked")]
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = cached

        # Repo was asked with OUR user_id — the mock returns what the caller
        # configured for THIS user. The link_repo default is [] already.
        result = await ListConnectorPlaylistsUseCase().execute(_cmd("alice"), uow)

        assert result.playlists[0].import_status == "not_imported"
        uow.get_playlist_link_repository().list_by_user_connector.assert_awaited_once_with(
            "alice", "spotify"
        )


class TestProjection:
    async def test_preserves_snapshot_id(self) -> None:
        cached = [_cache_cp("A", "s1", snapshot="snap-abc")]
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = cached

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        assert result.playlists[0].snapshot_id == "snap-abc"

    async def test_track_count_from_raw_metadata(self) -> None:
        """Browse-path playlists store total_tracks in raw_metadata, not items."""
        cp = _cache_cp("A", "s1", raw_metadata={"total_tracks": 247, "images": []})
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = [
            cp
        ]

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        assert result.playlists[0].track_count == 247

    async def test_track_count_falls_back_to_item_count(self) -> None:
        """No total_tracks in raw_metadata ⇒ the summary's counted items."""
        cp = _cache_cp("A", "s1", item_count=12)
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = [
            cp
        ]

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        assert result.playlists[0].track_count == 12

    async def test_image_url_extracted_defensively(self) -> None:
        cp = _cache_cp(
            "A",
            "s1",
            raw_metadata={
                "images": [{"url": "https://i.example/1.jpg", "height": 640}]
            },
        )
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = [
            cp
        ]

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        assert result.playlists[0].image_url == "https://i.example/1.jpg"

    @pytest.mark.parametrize(
        "raw_metadata",
        [
            {},
            {"images": []},
            {"images": "not-a-list"},
            {"images": [{"no_url": "x"}]},
        ],
    )
    async def test_missing_or_malformed_images_yield_none(self, raw_metadata) -> None:
        cp = _cache_cp("A", "s1", raw_metadata=raw_metadata)
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = [
            cp
        ]

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        assert result.playlists[0].image_url is None


class TestCurrentAssignments:
    async def test_active_assignments_surface_on_matching_row(self) -> None:
        cp_a = _cache_cp("A", "s1")
        cp_b = _cache_cp("B", "s2")
        assignment = PlaylistAssignment.create(
            user_id="default",
            connector_playlist_id=cp_a.id,
            action_type="add_tag",
            raw_action_value="mood:chill",
        )

        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = [
            cp_a,
            cp_b,
        ]
        uow.get_playlist_assignment_repository().list_for_user.return_value = [
            assignment
        ]

        result = await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)

        by_id = {p.connector_playlist_identifier: p for p in result.playlists}
        assert len(by_id["s1"].current_assignments) == 1
        assert by_id["s1"].current_assignments[0].action_value == "mood:chill"
        assert by_id["s2"].current_assignments == []

    async def test_an_assignment_on_a_refused_playlist_can_still_be_found(
        self,
    ) -> None:
        """The row names only what the user already knows: the identifier."""
        assignment = PlaylistAssignment.create(
            user_id="default",
            connector_playlist_id=uuid7(),
            action_type="add_tag",
            raw_action_value="mood:chill",
        )
        uow, _ = _uow_with_connector()
        cp_repo = uow.get_connector_playlist_repository()
        cp_repo.list_summaries_by_connector.return_value = []
        cp_repo.get_identifiers.side_effect = lambda connector, ids: dict.fromkeys(
            ids, "lost"
        )
        uow.get_playlist_assignment_repository().list_for_user.return_value = [
            assignment
        ]

        [row] = (await ListConnectorPlaylistsUseCase().execute(_cmd(), uow)).playlists

        assert (row.name, row.owner, row.track_count) == ("lost", None, 0)
        assert row.accessible is False
        assert [a.assignment_id for a in row.current_assignments] == [assignment.id]


class TestParameterisation:
    """Sanity check: connector_name flows from command to repo calls."""

    async def test_connector_name_threads_through_to_repos(self) -> None:
        """Using a non-Spotify connector_name routes to that connector's repo queries."""
        uow, _ = _uow_with_connector()
        uow.get_connector_playlist_repository().list_summaries_by_connector.return_value = []

        await ListConnectorPlaylistsUseCase().execute(
            _cmd(connector_name="lastfm"), uow
        )

        uow.get_connector_playlist_repository().list_summaries_by_connector.assert_awaited_with(
            "lastfm", user_id="default"
        )
