"""Unit tests for RefreshConnectorPlaylistsUseCase: snapshot skip,
failure isolation, connector resolution, no-work paths."""

from src.application.use_cases.refresh_connector_playlists import (
    RefreshConnectorPlaylistsCommand,
    RefreshConnectorPlaylistsUseCase,
)
from tests.fixtures import make_connector_playlist, make_mock_uow_with_connector


def _cp(
    identifier: str,
    name: str = "A",
    snapshot_id: str | None = "snap",
):
    return make_connector_playlist(
        connector_playlist_identifier=identifier,
        name=name,
        items=[],
        snapshot_id=snapshot_id,
    )


def _cmd(ids, connector_name="spotify", user="default", *, force=False):
    return RefreshConnectorPlaylistsCommand(
        user_id=user,
        connector_name=connector_name,
        connector_playlist_identifiers=ids,
        force=force,
    )


class TestSnapshotShortCircuit:
    async def test_cached_snapshot_skips_fetch(self) -> None:
        uow, connector = make_mock_uow_with_connector()
        uow.get_connector_playlist_repository().find_by_identifiers.return_value = [
            _cp("sp1", snapshot_id="snap-existing")
        ]

        result = await RefreshConnectorPlaylistsUseCase().execute(_cmd(["sp1"]), uow)

        connector.get_playlist.assert_not_called()
        assert list(result.skipped_unchanged) == ["sp1"]
        assert len(result.succeeded) == 0
        uow.commit.assert_not_called()

    async def test_null_snapshot_triggers_fetch(self) -> None:
        cp = _cp("sp1", snapshot_id="fresh")
        uow, connector = make_mock_uow_with_connector(get_playlist_return=cp)
        uow.get_connector_playlist_repository().find_by_identifiers.return_value = [
            _cp("sp1", snapshot_id=None)
        ]

        result = await RefreshConnectorPlaylistsUseCase().execute(_cmd(["sp1"]), uow)

        connector.get_playlist.assert_awaited_once_with("sp1", on_page=None)
        assert list(result.succeeded) == ["sp1"]
        uow.commit.assert_awaited_once()


class TestFailureIsolation:
    async def test_one_failure_others_succeed(self) -> None:
        async def fake_get_playlist(pid: str, **_kwargs):
            if pid == "bad":
                raise RuntimeError("404")
            return _cp(pid)

        uow, connector = make_mock_uow_with_connector()
        connector.get_playlist.side_effect = fake_get_playlist

        result = await RefreshConnectorPlaylistsUseCase().execute(
            _cmd(["good", "bad"]), uow
        )

        assert list(result.succeeded) == ["good"]
        assert len(result.failed) == 1
        assert result.failed[0].connector_playlist_identifier == "bad"
        assert "404" in result.failed[0].message


class TestConnectorThreading:
    async def test_connector_name_scopes_cache_lookup_and_fetch(self) -> None:
        """A non-default connector reaches both the cache lookup and the provider."""
        cp = _cp("td1")
        uow, _ = make_mock_uow_with_connector(get_playlist_return=cp)

        result = await RefreshConnectorPlaylistsUseCase().execute(
            _cmd(["td1"], connector_name="tidal"), uow
        )

        uow.get_connector_playlist_repository().find_by_identifiers.assert_awaited_once_with(
            "tidal", ["td1"], user_id="default"
        )
        uow.get_service_connector_provider().get_connector.assert_called_with("tidal")
        assert list(result.succeeded) == ["td1"]


class TestNoWork:
    async def test_empty_ids_returns_empty_result(self) -> None:
        uow, connector = make_mock_uow_with_connector()

        result = await RefreshConnectorPlaylistsUseCase().execute(_cmd([]), uow)

        connector.get_playlist.assert_not_called()
        assert len(result.succeeded) == 0
        assert len(result.skipped_unchanged) == 0
        assert len(result.failed) == 0
        uow.commit.assert_not_called()

    async def test_dedup_repeated_ids(self) -> None:
        cp = _cp("sp1")
        uow, connector = make_mock_uow_with_connector(get_playlist_return=cp)

        result = await RefreshConnectorPlaylistsUseCase().execute(
            _cmd(["sp1", "sp1", "sp1"]), uow
        )

        connector.get_playlist.assert_awaited_once()
        assert list(result.succeeded) == ["sp1"]


class TestForce:
    """``force=True`` bypasses the snapshot-fresh short-circuit."""

    async def test_force_refetches_cached_snapshot(self) -> None:
        """A normally-skipped fresh-cache id IS fetched when force=True."""
        cp = _cp("sp1", snapshot_id="snap-fresh")
        uow, connector = make_mock_uow_with_connector(get_playlist_return=cp)
        uow.get_connector_playlist_repository().find_by_identifiers.return_value = [
            _cp("sp1", snapshot_id="snap-existing")
        ]

        result = await RefreshConnectorPlaylistsUseCase().execute(
            _cmd(["sp1"], force=True), uow
        )

        connector.get_playlist.assert_awaited_once_with("sp1", on_page=None)
        assert list(result.succeeded) == ["sp1"]
        assert list(result.skipped_unchanged) == []
        uow.commit.assert_awaited_once()

    async def test_force_false_preserves_short_circuit(self) -> None:
        """Default force=False preserves the existing skip behavior."""
        uow, connector = make_mock_uow_with_connector()
        uow.get_connector_playlist_repository().find_by_identifiers.return_value = [
            _cp("sp1", snapshot_id="snap-existing")
        ]

        result = await RefreshConnectorPlaylistsUseCase().execute(
            _cmd(["sp1"], force=False), uow
        )

        connector.get_playlist.assert_not_called()
        assert list(result.skipped_unchanged) == ["sp1"]
