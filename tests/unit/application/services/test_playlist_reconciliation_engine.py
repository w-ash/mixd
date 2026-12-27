"""Unit tests for PlaylistReconciliationEngine.

Locks in the behaviours the old push/pull/preview paths got wrong:
- safety + diff are computed against the FRESHLY FETCHED remote (not the
  canonical-self the old code diffed, which made the guard dead and push a no-op),
- an unchanged remote is a no-op (idempotent re-runs),
- pull overwrites the canonical; push sends ops to the connector.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid7

import pytest

from src.application.services.playlist_reconciliation_engine import (
    PlaylistReconciliationEngine,
    compute_confirm_token,
)
from src.domain.entities.playlist import (
    ConnectorPlaylist,
    ConnectorTrackRef,
    Playlist,
    PlaylistEntry,
)
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection
from src.domain.exceptions import ConfirmationRequiredError, ConnectorSyncError
from src.domain.playlist.reconciliation import SyncPlan
from tests.fixtures import (
    TEST_USER_ID,
    make_connector_playlist,
    make_connector_playlist_item,
    make_mock_metric_config,
    make_mock_uow_with_connector,
    make_track,
)
from tests.fixtures.service_playlists import (
    FakePlaylistService,
    RemotePlaylists,
    SongSearch,
)

_ENGINE_MOD = "src.application.services.playlist_reconciliation_engine"


def _link(direction: SyncDirection) -> PlaylistLink:
    return PlaylistLink(
        id=uuid7(),
        playlist_id=uuid7(),
        connector_name="spotify",
        connector_playlist_identifier="ext1",
        sync_direction=direction,
    )


def _tracks(count: int, start: int = 0):
    """Tracks each carrying a distinct spotify connector id (s0, s1, …)."""
    return [
        make_track(title=f"T{i}", connector_track_identifiers={"spotify": f"s{i}"})
        for i in range(start, start + count)
    ]


def _canonical(tracks) -> Playlist:
    return Playlist(
        name="Canon",
        entries=[PlaylistEntry(track=t) for t in tracks],
        user_id=TEST_USER_ID,
    )


def _remote(spotify_ids: list[str], *, snapshot: str = "snap") -> ConnectorPlaylist:
    return make_connector_playlist(
        items=[
            make_connector_playlist_item(sid, i) for i, sid in enumerate(spotify_ids)
        ],
        snapshot_id=snapshot,
    )


def _engine() -> PlaylistReconciliationEngine:
    return PlaylistReconciliationEngine(metric_config=make_mock_metric_config())


def _uow_with(canonical: Playlist, resolve_map: dict | None = None, *, base=None):
    uow, _ = make_mock_uow_with_connector()
    uow.get_playlist_repository().get_playlist_by_id = AsyncMock(return_value=canonical)
    uow.get_connector_repository().find_tracks_by_connectors = AsyncMock(
        return_value=resolve_map or {}
    )
    uow.get_playlist_sync_base_repository().get_for_link = AsyncMock(return_value=base)
    return uow


async def _push(
    canonical: Playlist, resolve_map: dict, remote_ids: list[str], **options
):
    """Push to a service that keeps its songs. Gives the result and those songs."""
    remote = RemotePlaylists({"ext1": remote_ids})
    uow = _uow_with(canonical, resolve_map)
    uow.get_service_connector_provider().get_connector.return_value = (
        FakePlaylistService(remote, "spotify")
    )
    link = _link(SyncDirection.PUSH)
    result = await _engine().apply(
        link, SyncDirection.PUSH, uow, user_id="u", **options
    )
    return result, remote.songs["ext1"], link, uow


def _known(tracks) -> dict:
    return {("spotify", t.connector_track_identifiers["spotify"]): t for t in tracks}


class TestSafetyAgainstFreshRemote:
    async def test_destructive_push_flags_against_fetched_remote(self):
        # Canonical has 5 tracks; the FRESH remote has 150, all known to mixd, so
        # the push would remove 145. The gate must count those same 145.
        all_tracks = _tracks(150)

        with pytest.raises(ConfirmationRequiredError) as exc:
            await _push(
                _canonical(all_tracks[:5]),
                _known(all_tracks),
                [f"s{i}" for i in range(150)],
            )

        assert exc.value.removals == 145

    async def test_confirmed_destructive_push_proceeds(self):
        all_tracks = _tracks(150)

        result, songs, link, uow = await _push(
            _canonical(all_tracks[:5]),
            _known(all_tracks),
            [f"s{i}" for i in range(150)],
            confirmed=True,
        )

        assert result.skipped is False
        assert result.tracks_removed == 145
        assert songs == [f"s{i}" for i in range(5)]
        # The link now agrees with the post-write remote snapshot.
        base = uow.get_playlist_sync_base_repository().upsert.await_args.args[0]
        assert (base.link_id, base.user_id, base.base_snapshot_id) == (
            link.id,
            "u",
            "after",
        )

    async def test_an_entry_that_mixd_doesnt_know_is_no_removal(self):
        tracks = _tracks(2)

        result, songs, _, _ = await _push(
            _canonical(tracks), _known(tracks), ["local", "s1", "s0"]
        )

        assert (result.tracks_moved, result.tracks_removed) == (1, 0)
        assert "local" in songs
        assert [song for song in songs if song != "local"] == ["s0", "s1"]

    async def test_an_equal_playlist_is_left_alone(self):
        tracks = _tracks(2)

        result, songs, _, _ = await _push(
            _canonical(tracks), _known(tracks), ["s0", "s1"]
        )

        assert result.skipped is True
        assert songs == ["s0", "s1"]


class TestPushTargetResolvedOnly:
    """A PUSH gate counts removals against RESOLVED canonical tracks only — matching
    what the executor can place. An unresolved canonical entry whose source id has
    since become resolvable on the remote must not mask the removal the executor
    performs (the gate/execution divergence fix)."""

    async def test_unresolved_entries_do_not_mask_push_removals(self):
        # Canonical: 1 resolved track (s0) + 12 entries still UNRESOLVED locally
        # (x0..x11). On the remote those 12 ids have since become resolvable, so the
        # executor — diffing the resolved remote (13) against the resolved canonical
        # (just s0) — would remove 12. The gate must flag that, not treat the still-
        # unresolved canonical refs as "kept" (0 removals → silent destructive push).
        resolved = _tracks(1)[0]
        now_resolvable = [
            make_track(title=f"X{i}", connector_track_identifiers={"spotify": f"x{i}"})
            for i in range(12)
        ]
        unresolved = [
            PlaylistEntry(
                track=None,
                connector_track_ref=ConnectorTrackRef(
                    connector_name="spotify", connector_track_identifier=f"x{i}"
                ),
            )
            for i in range(12)
        ]
        canonical = Playlist(
            name="Canon",
            entries=[PlaylistEntry(track=resolved), *unresolved],
            user_id=TEST_USER_ID,
        )
        resolve_map = {("spotify", "s0"): resolved} | {
            ("spotify", f"x{i}"): now_resolvable[i] for i in range(12)
        }

        with pytest.raises(ConfirmationRequiredError) as exc:
            await _push(canonical, resolve_map, ["s0", *(f"x{i}" for i in range(12))])
        assert exc.value.removals == 12


class TestPullSafetyDenominator:
    """A PULL gate counts EVERY canonical position, incl. cross-matched tracks
    with no id on this connector — they're removed by the pull, so they can't be
    invisible to the destructive gate (which would let it silently wipe them)."""

    async def test_pull_counts_tracks_without_this_connector_id(self):
        # Canonical: 1 spotify track (s0) + 12 cross-matched tracks with NO spotify
        # id. The remote has only s0, so a pull would remove the 12 — the gate must
        # see 12 removals over 13, not 0 over 1 (which the old id-only count gave).
        on_spotify = make_track(
            title="S", connector_track_identifiers={"spotify": "s0"}
        )
        no_spotify = [
            make_track(
                title=f"MB{i}", connector_track_identifiers={"musicbrainz": f"mb{i}"}
            )
            for i in range(12)
        ]
        canonical = _canonical([on_spotify, *no_spotify])
        remote = _remote(["s0"])
        uow = _uow_with(canonical)

        with patch(
            f"{_ENGINE_MOD}.sync_connector_playlist", AsyncMock(return_value=remote)
        ):
            with pytest.raises(ConfirmationRequiredError) as exc:
                await _engine().apply(
                    _link(SyncDirection.PULL),
                    SyncDirection.PULL,
                    uow,
                    user_id="u",
                    confirmed=False,
                )
        assert exc.value.removals == 12
        assert exc.value.total == 13


class TestIdempotency:
    async def test_unchanged_remote_is_noop(self):
        tracks = _tracks(3)
        canonical = _canonical(tracks)
        remote = _remote([t.connector_track_identifiers["spotify"] for t in tracks])
        uow = _uow_with(canonical)

        with patch(
            f"{_ENGINE_MOD}.sync_connector_playlist", AsyncMock(return_value=remote)
        ):
            result = await _engine().apply(
                _link(SyncDirection.PULL), SyncDirection.PULL, uow, user_id="u"
            )
        assert result.skipped is True


class TestPullApply:
    async def test_pull_overwrites_canonical(self):
        remote_tracks = _tracks(3)
        canonical = _canonical(remote_tracks[:1])  # subset → non-destructive add
        remote = _remote([
            t.connector_track_identifiers["spotify"] for t in remote_tracks
        ])
        uow = _uow_with(canonical)

        engine = _engine()
        link = _link(SyncDirection.PULL)

        with (
            patch(
                f"{_ENGINE_MOD}.sync_connector_playlist", AsyncMock(return_value=remote)
            ),
            patch(f"{_ENGINE_MOD}.upsert_canonical_playlist", AsyncMock()) as upsert,
        ):
            result = await engine.apply(link, SyncDirection.PULL, uow, user_id="u")
        upsert.assert_awaited_once_with(
            remote,
            "spotify",
            "ext1",
            uow,
            metric_config=engine.metric_config,
            user_id="u",
        )
        # The canonical now matches the fetched remote's snapshot.
        base = uow.get_playlist_sync_base_repository().upsert.await_args.args[0]
        assert (base.link_id, base.base_snapshot_id) == (link.id, "snap")
        assert result.skipped is False
        assert result.direction == SyncDirection.PULL
        assert result.tracks_added == 2


class TestConfirmToken:
    """The secret-less staleness hash for the destructive-sync confirm flow."""

    @staticmethod
    def _plan(*, add: int = 0, remove: int = 0, noop: bool = False) -> SyncPlan:
        return SyncPlan(
            direction=SyncDirection.PUSH,
            tracks_to_add=add,
            tracks_to_remove=remove,
            is_noop=noop,
        )

    def test_stable_for_same_inputs(self) -> None:
        link_id = uuid7()
        plan = self._plan(remove=40)
        a = compute_confirm_token(
            link_id=link_id, direction=SyncDirection.PUSH, snapshot_id="s1", plan=plan
        )
        b = compute_confirm_token(
            link_id=link_id, direction=SyncDirection.PUSH, snapshot_id="s1", plan=plan
        )
        assert a == b

    def test_changes_when_remote_snapshot_changes(self) -> None:
        link_id = uuid7()
        plan = self._plan(remove=40)
        a = compute_confirm_token(
            link_id=link_id, direction=SyncDirection.PUSH, snapshot_id="s1", plan=plan
        )
        b = compute_confirm_token(
            link_id=link_id, direction=SyncDirection.PUSH, snapshot_id="s2", plan=plan
        )
        assert a != b

    def test_changes_when_plan_changes(self) -> None:
        link_id = uuid7()
        a = compute_confirm_token(
            link_id=link_id,
            direction=SyncDirection.PUSH,
            snapshot_id="s1",
            plan=self._plan(remove=40),
        )
        b = compute_confirm_token(
            link_id=link_id,
            direction=SyncDirection.PUSH,
            snapshot_id="s1",
            plan=self._plan(remove=41),
        )
        assert a != b


class TestSongsInDoubt:
    async def test_a_push_without_an_answer_asks_for_no_yes_and_writes_nothing(self):
        """Every song would go, and a yes to that would empty the playlist."""
        there = _tracks(3)
        remote = RemotePlaylists({"ext1": ["s0", "s1", "s2"]})
        uow = _uow_with(_canonical([make_track(title="New")]), _known(there))
        uow.get_service_connector_provider().get_connector.return_value = (
            FakePlaylistService(remote, "spotify")
        )
        SongSearch(down=True).answer_for(uow)

        with pytest.raises(ConnectorSyncError, match="1 of 1 songs got no answer"):
            await _engine().apply(
                _link(SyncDirection.PUSH), SyncDirection.PUSH, uow, user_id="u"
            )

        assert remote.writes == []

    async def test_a_song_that_mixd_has_no_id_for_is_looked_up_and_pushed(self):
        there = _tracks(1)
        new = make_track(title="New", isrc="GBAYE9300009", duration_ms=200_000)
        remote = RemotePlaylists({"ext1": ["s0"]})
        uow = _uow_with(_canonical([*there, new]), _known(there))
        uow.get_service_connector_provider().get_connector.return_value = (
            FakePlaylistService(remote, "spotify")
        )
        SongSearch(has={"New": "s9"}).answer_for(uow)

        result = await _engine().apply(
            _link(SyncDirection.PUSH), SyncDirection.PUSH, uow, user_id="u"
        )

        assert remote.songs["ext1"] == ["s0", "s9"]
        assert (result.tracks_added, result.tracks_dropped) == (1, 0)
