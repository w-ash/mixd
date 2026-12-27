"""Integration tests for PlaylistReconciliationEngine against real persistence.

The unit tests mock the repos; these exercise the full pull stack on a real DB —
fetch (mocked network) → resolve/ingest → upsert canonical → record base — and
prove a re-run with unchanged remote is an idempotent no-op (the import-no-op bug
fix: the old code skipped on snapshot presence; the engine actually compares).
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.services.playlist_reconciliation_engine import (
    PlaylistReconciliationEngine,
)
from src.domain.entities import ConnectorArtistCredit
from src.domain.entities.playlist import ConnectorPlaylist, ConnectorPlaylistItem
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection
from src.domain.entities.track import ConnectorTrack
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from src.infrastructure.persistence.database.models import (
    DBConnectorPlaylist,
    DBPlaylist,
    DBPlaylistMapping,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID, make_mock_metric_config
from tests.fixtures.service_playlists import FakePlaylistService, RemotePlaylists

_ENGINE_MOD = "src.application.services.playlist_reconciliation_engine"
_RESOLVER_MOD = "src.application.use_cases._shared.connector_resolver"


async def _make_link(session: AsyncSession, external_id: str) -> PlaylistLink:
    now = datetime.now(UTC)
    playlist = DBPlaylist(
        name="Canon",
        track_count=0,
        created_at=now,
        updated_at=now,
        user_id=TEST_USER_ID,
    )
    connector_playlist = DBConnectorPlaylist(
        connector_name="spotify",
        connector_playlist_identifier=external_id,
        name="External",
        is_public=False,
        items=[],
        raw_metadata={},
        last_updated=now,
        created_at=now,
        updated_at=now,
    )
    session.add_all([playlist, connector_playlist])
    await session.flush()
    mapping = DBPlaylistMapping(
        user_id=TEST_USER_ID,
        playlist_id=playlist.id,
        connector_name="spotify",
        connector_playlist_id=connector_playlist.id,
        sync_direction="pull",
        created_at=now,
        updated_at=now,
    )
    session.add(mapping)
    await session.flush()
    return PlaylistLink(
        id=mapping.id,
        playlist_id=playlist.id,
        connector_name="spotify",
        connector_playlist_identifier=external_id,
        sync_direction=SyncDirection.PULL,
    )


def _remote(external_id: str, track_ids: list[str], snapshot: str) -> ConnectorPlaylist:
    return ConnectorPlaylist(
        connector_name="spotify",
        connector_playlist_identifier=external_id,
        name="External",
        snapshot_id=snapshot,
        items=[
            ConnectorPlaylistItem(
                connector_track_identifier=tid,
                position=i,
                extras={
                    "full_track_data": {
                        "id": tid,
                        "name": f"Track {tid}",
                        "artists": [{"name": f"Artist {tid}"}],
                    }
                },
            )
            for i, tid in enumerate(track_ids)
        ],
    )


def _fake_conversion_connector() -> MagicMock:
    conn = MagicMock()

    def convert(data: dict) -> ConnectorTrack:
        return ConnectorTrack(
            connector_name="spotify",
            connector_track_identifier=data["id"],
            title=data.get("name") or "Untitled",
            artists=[
                ConnectorArtistCredit(credited_name=a["name"])
                for a in data.get("artists", [])
            ],
            album_identifier=None,
        )

    conn.convert_track_to_connector.side_effect = convert
    return conn


async def _canonical_track_count(session: AsyncSession, playlist_id: UUID) -> int:
    uow = get_unit_of_work(session)
    playlist = await uow.get_playlist_repository().get_playlist_by_id(
        playlist_id, user_id=TEST_USER_ID
    )
    return len(playlist.entries)


class TestPullRoundTrip:
    async def test_pull_populates_canonical_and_records_base(self, db_session):
        link = await _make_link(db_session, "ext-pull-1")
        remote = _remote("ext-pull-1", ["t1", "t2", "t3"], snapshot="snap1")
        engine = PlaylistReconciliationEngine(metric_config=make_mock_metric_config())

        with (
            patch(f"{_ENGINE_MOD}.sync_connector_playlist", return_value=remote),
            patch(
                f"{_RESOLVER_MOD}.resolve_track_conversion_connector",
                return_value=_fake_conversion_connector(),
            ),
        ):
            result = await engine.apply(
                link,
                SyncDirection.PULL,
                get_unit_of_work(db_session),
                user_id=TEST_USER_ID,
            )

        assert result.skipped is False
        # Canonical now holds the 3 fetched tracks.
        assert await _canonical_track_count(db_session, link.playlist_id) == 3
        # Base recorded with the remote snapshot.
        base = (
            await get_unit_of_work(db_session)
            .get_playlist_sync_base_repository()
            .get_for_link(link.id)
        )
        assert base is not None
        assert base.base_snapshot_id == "snap1"

    async def test_unchanged_remote_second_pull_is_noop(self, db_session):
        link = await _make_link(db_session, "ext-pull-2")
        remote = _remote("ext-pull-2", ["t1", "t2"], snapshot="snap1")
        engine = PlaylistReconciliationEngine(metric_config=make_mock_metric_config())

        with (
            patch(f"{_ENGINE_MOD}.sync_connector_playlist", return_value=remote),
            patch(
                f"{_RESOLVER_MOD}.resolve_track_conversion_connector",
                return_value=_fake_conversion_connector(),
            ),
        ):
            first = await engine.apply(
                link,
                SyncDirection.PULL,
                get_unit_of_work(db_session),
                user_id=TEST_USER_ID,
            )
            # Second pull with the SAME remote → nothing to change.
            second = await engine.apply(
                link,
                SyncDirection.PULL,
                get_unit_of_work(db_session),
                user_id=TEST_USER_ID,
            )

        assert first.skipped is False
        assert second.skipped is True
        assert await _canonical_track_count(db_session, link.playlist_id) == 2


class TestPushRoundTrip:
    async def test_push_executes_and_records_post_push_base(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ):
        # Pull first, so that mixd has the songs, then push after the service lost
        # one and changed the order.
        link = await _make_link(db_session, "ext-push-1")
        remote = RemotePlaylists({"ext-push-1": ["t1", "t2", "t3"]})
        service = FakePlaylistService(remote, "spotify")
        registry = discover_connectors()
        monkeypatch.setattr(
            discovery,
            "_connectors_cache",
            registry | {"spotify": registry["spotify"] | {"factory": lambda: service}},
        )
        engine = PlaylistReconciliationEngine(metric_config=make_mock_metric_config())

        await engine.apply(
            link,
            SyncDirection.PULL,
            get_unit_of_work(db_session),
            user_id=TEST_USER_ID,
        )
        remote.songs["ext-push-1"] = ["t2", "t1"]
        result = await engine.apply(
            link,
            SyncDirection.PUSH,
            get_unit_of_work(db_session),
            user_id=TEST_USER_ID,
        )

        assert result.skipped is False
        assert result.direction == SyncDirection.PUSH
        assert remote.songs["ext-push-1"] == ["t1", "t2", "t3"]
        base = (
            await get_unit_of_work(db_session)
            .get_playlist_sync_base_repository()
            .get_for_link(link.id)
        )
        assert base is not None
        assert base.base_snapshot_id == "after"
