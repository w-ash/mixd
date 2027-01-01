"""Tests for the playlist CLI commands.

Focus on the CLI command contract — argument parsing, reference
resolution, the service, the direction, validation errors, and clean error
output. Use-case behavior itself is covered by
``test_import_connector_playlist_as_canonical.py``,
``test_apply_playlist_assignments.py``, and ``test_list_connector_playlists.py``.
"""

from collections.abc import Sequence
import re
from unittest.mock import AsyncMock, patch
from uuid import uuid4, uuid7

import pytest
from typer.testing import CliRunner

from src.application.services.connector_playlist_sync_service import RefreshFailure
from src.application.use_cases.create_playlist_assignments import (
    CreatePlaylistAssignmentsResult,
)
from src.application.use_cases.import_connector_playlist_as_canonical import (
    CanonicalImportFailure,
    CanonicalImportOutcome,
    ImportConnectorPlaylistsAsCanonicalResult,
)
from src.application.use_cases.list_connector_playlists import (
    ConnectorPlaylistView,
    ImportStatus,
    ListConnectorPlaylistsResult,
)
from src.application.use_cases.preview_playlist_assignments import (
    PreviewPlaylistAssignmentsResult,
    ReplacedRule,
)
from src.application.use_cases.refresh_connector_playlists import (
    RefreshConnectorPlaylistsResult,
)
from src.domain.entities.playlist_link import SyncDirection
from src.infrastructure.connectors import discovery
from src.infrastructure.connectors.discovery import discover_connectors
from src.interface.cli.app import app
from src.interface.cli.playlist_commands import _resolve_connector_playlist_id
from tests.fixtures import TEST_USER_ID, plain
from tests.fixtures.service_playlists import (
    FakePlaylistService,
    RemotePlaylists,
    fake_playlists_config,
)

runner = CliRunner()


@pytest.fixture(autouse=True)
def _one_connected_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """Spotify is connected, so no command has to name a service."""
    monkeypatch.setattr(_CONNECTED_PATCH, AsyncMock(return_value={"spotify"}))


_IMPORT_PATCH = (
    "src.application.use_cases.import_connector_playlist_as_canonical."
    "run_import_connector_playlists_as_canonical"
)
_LIST_PATCH = "src.interface.cli.playlist_commands.run_list_connector_playlists"
_CONNECTED_PATCH = "src.interface.cli.cli_helpers.connected_services"
_REFRESH_PATCH = (
    "src.application.use_cases.refresh_connector_playlists."
    "run_refresh_connector_playlists"
)


def _view(
    identifier: str,
    name: str,
    *,
    status: ImportStatus = "not_imported",
    track_count: int = 10,
    accessible: bool = True,
    can_add: bool = True,
) -> ConnectorPlaylistView:
    return ConnectorPlaylistView(
        connector_playlist_identifier=identifier,
        connector_playlist_db_id=uuid7(),
        name=name,
        description=None,
        owner="ash",
        image_url=None,
        track_count=track_count,
        can_add=can_add,
        snapshot_id="snap",
        collaborative=False,
        is_public=False,
        import_status=status,
        accessible=accessible,
    )


def _listing(views: Sequence[ConnectorPlaylistView]) -> ListConnectorPlaylistsResult:
    return ListConnectorPlaylistsResult(playlists=views, from_cache=True)


def _empty_import_result() -> ImportConnectorPlaylistsAsCanonicalResult:
    return ImportConnectorPlaylistsAsCanonicalResult(
        succeeded=[], skipped_unchanged=[], failed=[]
    )


class TestBrowse:
    """Cached browse reads the use case; filtering is client-side."""

    def test_renders_cached_results_without_force_refresh(self) -> None:
        views = [_view("sp1", "Chill Vibes"), _view("sp2", "Workout")]
        list_mock = AsyncMock(return_value=_listing(views))

        with patch(
            _LIST_PATCH,
            list_mock,
        ):
            result = runner.invoke(app, ["playlist", "browse"])

        assert result.exit_code == 0, result.output
        assert "Chill Vibes" in result.output
        assert "Workout" in result.output
        list_mock.assert_awaited_once()
        call_kwargs = list_mock.await_args.kwargs
        assert call_kwargs["force_refresh"] is False
        assert "Traceback" not in result.output

    def test_not_imported_filter(self) -> None:
        views = [
            _view("sp1", "Chill Vibes", status="imported"),
            _view("sp2", "Workout", status="not_imported"),
        ]
        with patch(
            _LIST_PATCH,
            AsyncMock(return_value=_listing(views)),
        ):
            result = runner.invoke(app, ["playlist", "browse", "--not-imported"])

        assert result.exit_code == 0, result.output
        assert "Workout" in result.output
        assert "Chill Vibes" not in result.output

    def test_a_playlist_that_takes_no_songs_is_marked(self) -> None:
        views = [_view("sp1", "Chill Vibes", can_add=False), _view("sp2", "Workout")]
        with patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))):
            result = runner.invoke(app, ["playlist", "browse"], env={"COLUMNS": "200"})

        marked = [line for line in result.output.splitlines() if "read only" in line]
        assert len(marked) == 1
        assert "Chill Vibes" in marked[0]


class TestImportResolution:
    """Name-or-ID resolution against the cached listing."""

    def test_resolves_by_name(self) -> None:
        views = [_view("sp1", "Chill Vibes"), _view("sp2", "Workout Bangers")]
        import_mock = AsyncMock(return_value=_empty_import_result())

        with (
            patch(
                _LIST_PATCH,
                AsyncMock(return_value=_listing(views)),
            ),
            patch(
                _IMPORT_PATCH,
                import_mock,
            ),
        ):
            result = runner.invoke(app, ["playlist", "import", "Chill Vibes"])

        assert result.exit_code == 0, result.output
        call_kwargs = import_mock.await_args.kwargs
        assert list(call_kwargs["connector_playlist_identifiers"]) == ["sp1"]
        assert "Traceback" not in result.output

    def test_ambiguous_name_produces_clean_error(self) -> None:
        views = [_view("sp1", "Chill Morning"), _view("sp2", "Chill Evening")]
        with (
            patch(
                _LIST_PATCH,
                AsyncMock(return_value=_listing(views)),
            ),
            patch(
                _IMPORT_PATCH,
                AsyncMock(return_value=_empty_import_result()),
            ),
        ):
            result = runner.invoke(app, ["playlist", "import", "Chill"])

        assert result.exit_code == 1
        assert "matches multiple" in result.output
        assert "Traceback" not in result.output


class TestAPlaylistThatIsGone:
    """A rule keeps its name, and a new playlist can have the same one."""

    _GONE = _view("old", "Road Trip", accessible=False)
    _HERE = _view("new", "Road Trip")

    def test_the_name_means_the_one_that_is_here(self) -> None:
        import_mock = AsyncMock(return_value=_empty_import_result())
        with (
            patch(
                _LIST_PATCH, AsyncMock(return_value=_listing([self._GONE, self._HERE]))
            ),
            patch(_IMPORT_PATCH, import_mock),
        ):
            result = runner.invoke(app, ["playlist", "import", "Road Trip"])

        assert result.exit_code == 0, result.output
        sent = import_mock.await_args.kwargs["connector_playlist_identifiers"]
        assert list(sent) == ["new"]

    @pytest.mark.parametrize(
        ("views", "found"), [([_GONE, _HERE], _HERE), ([_GONE], _GONE)]
    )
    def test_its_rule_can_be_removed_by_name(
        self, views: list[ConnectorPlaylistView], found: ConnectorPlaylistView
    ) -> None:
        with patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))):
            playlist = _resolve_connector_playlist_id("Road Trip", None, gone_too=True)

        assert playlist == found.connector_playlist_db_id


class TestImportDirection:
    """Import always pulls (external → canonical)."""

    def test_import_relies_on_pull_default(self) -> None:
        views = [_view("sp1", "A")]
        import_mock = AsyncMock(return_value=_empty_import_result())
        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_IMPORT_PATCH, import_mock),
        ):
            result = runner.invoke(app, ["playlist", "import", "sp1"])

        assert result.exit_code == 0, result.output
        # Import never passes a direction — it relies on the wrapper's PULL default.
        assert "sync_direction" not in import_mock.await_args.kwargs


class TestImportAllNotImported:
    """`--all --not-imported` should skip playlists that already have links."""

    def test_skips_already_imported(self) -> None:
        views = [
            _view("sp1", "Already", status="imported"),
            _view("sp2", "New A", status="not_imported"),
            _view("sp3", "New B", status="not_imported"),
        ]
        import_mock = AsyncMock(return_value=_empty_import_result())

        with (
            patch(
                _LIST_PATCH,
                AsyncMock(return_value=_listing(views)),
            ),
            patch(
                _IMPORT_PATCH,
                import_mock,
            ),
        ):
            result = runner.invoke(
                app, ["playlist", "import", "--all", "--not-imported"]
            )

        assert result.exit_code == 0, result.output
        sent_ids = set(import_mock.await_args.kwargs["connector_playlist_identifiers"])
        assert sent_ids == {"sp2", "sp3"}
        assert "Traceback" not in result.output

    def test_skips_a_playlist_that_the_account_no_longer_shows(self) -> None:
        views = [_view("sp1", "Mine"), _view("lost", "lost", accessible=False)]
        import_mock = AsyncMock(return_value=_empty_import_result())

        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_IMPORT_PATCH, import_mock),
        ):
            result = runner.invoke(app, ["playlist", "import", "--all"])

        assert result.exit_code == 0, result.output
        assert import_mock.await_args.kwargs["connector_playlist_identifiers"] == [
            "sp1"
        ]

    def test_summary_counts_succeeded_and_skipped_playlists(self) -> None:
        # Two imported, one unchanged: distinct counts, so a swap shows.
        views = [_view("sp1", "A"), _view("sp2", "B"), _view("sp3", "C")]
        import_result = ImportConnectorPlaylistsAsCanonicalResult(
            succeeded=[
                CanonicalImportOutcome(
                    connector_playlist_identifier=identifier,
                    canonical_playlist_id=uuid4(),
                    resolved=10,
                    unresolved=0,
                )
                for identifier in ("sp1", "sp2")
            ],
            skipped_unchanged=["sp3"],
            failed=[],
        )
        with (
            patch(
                _LIST_PATCH,
                AsyncMock(return_value=_listing(views)),
            ),
            patch(
                _IMPORT_PATCH,
                AsyncMock(return_value=import_result),
            ),
        ):
            result = runner.invoke(app, ["playlist", "import", "--all"])

        assert result.exit_code == 0, result.output
        output = plain(result.output)
        assert re.search(r"Succeeded\W+2\b", output)
        assert re.search(r"Skipped\W+1\b", output)
        assert re.search(r"Failed\W+0\b", output)
        assert re.search(r"Total\W+3\b", output)

    def test_renders_per_item_failures_then_summary(self) -> None:
        # A failed item surfaces as a "Failed:" line AND is counted in the
        # summary — the path the shared report_connector_batch_outcome
        # helper owns (DUP-06 consolidation).
        views = [_view("sp1", "A")]
        import_result = ImportConnectorPlaylistsAsCanonicalResult(
            succeeded=[],
            skipped_unchanged=[],
            failed=[
                CanonicalImportFailure(
                    connector_playlist_identifier="sp1",
                    message="connector rejected the push",
                )
            ],
        )
        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_IMPORT_PATCH, AsyncMock(return_value=import_result)),
        ):
            result = runner.invoke(app, ["playlist", "import", "--all"])

        assert result.exit_code == 0, result.output
        assert "Failed:" in result.output
        assert "sp1" in result.output
        assert "connector rejected the push" in result.output
        assert "Traceback" not in result.output


class TestAssignmentValidation:
    """`mixd playlist assign` rejects bad action types + values cleanly."""

    def test_invalid_action_rejected(self) -> None:
        result = runner.invoke(
            app,
            [
                "playlist",
                "assign",
                "Chill",
                "--action",
                "not_a_real_action",
                "--value",
                "star",
            ],
        )
        assert result.exit_code == 2
        assert "set_preference" in result.output
        assert "Traceback" not in result.output

    def test_invalid_preference_value_rejected(self) -> None:
        result = runner.invoke(
            app,
            [
                "playlist",
                "assign",
                "Chill",
                "--action",
                "set_preference",
                "--value",
                "love",
            ],
        )
        assert result.exit_code == 2
        assert "must be one of" in result.output
        assert "Traceback" not in result.output

    def test_invalid_tag_value_rejected(self) -> None:
        result = runner.invoke(
            app,
            [
                "playlist",
                "assign",
                "Chill",
                "--action",
                "add_tag",
                "--value",
                "bad/tag",
            ],
        )
        assert result.exit_code == 2
        assert "Traceback" not in result.output


class TestAssignReplacesARatingRule:
    """It names the old rule, and the user chooses what happens to its songs."""

    _ASSIGN = ("playlist", "assign", "Chill", "-a", "set_preference", "-v", "yah")

    @pytest.mark.parametrize(
        ("flags", "songs", "typed", "sent"),
        [
            ([], 31, "change\n", "change"),
            ([], 31, "keep\n", "keep"),
            (["--replaced-ratings", "keep"], 31, "", "keep"),
            # Nothing to choose for no songs.
            ([], 0, "", None),
        ],
    )
    def test_the_choice_reaches_the_rule(
        self, flags: list[str], songs: int, typed: str, sent: str | None
    ) -> None:
        view = _view("sp1", "Chill Vibes")
        old = ReplacedRule(view.connector_playlist_db_id, "Chill Vibes", "star")
        create = AsyncMock(
            return_value=CreatePlaylistAssignmentsResult(
                "spotify", [], created=1, changed_count=songs
            )
        )
        use_cases = "src.application.use_cases"
        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing([view]))),
            patch(
                f"{use_cases}.preview_playlist_assignments."
                "run_preview_playlist_assignments",
                AsyncMock(return_value=PreviewPlaylistAssignmentsResult([old], songs)),
            ),
            patch(
                f"{use_cases}.create_playlist_assignments."
                "run_create_playlist_assignments",
                create,
            ),
        ):
            result = runner.invoke(
                app,
                [*self._ASSIGN, *flags],
                input=typed,
            )

        assert result.exit_code == 0, result.output
        output = " ".join(plain(result.output).split())
        assert "replaces the rule set_preference=star of Chill Vibes" in output
        assert f"still have its rating: {songs}" in output
        assert ("or keep them?" in output) == bool(typed)
        assert create.await_args.kwargs["replaced_ratings"] == sent

    def test_another_choice_is_refused(self) -> None:
        result = runner.invoke(app, [*self._ASSIGN, "--replaced-ratings", "drop"])

        assert result.exit_code == 2
        assert "change or keep" in plain(result.output)


class TestImportRefresh:
    """``--refresh`` forwards force=True to the import use case."""

    @pytest.mark.parametrize(
        ("flags", "expected_force"), [(["--refresh"], True), ([], False)]
    )
    def test_refresh_flag_maps_to_force(
        self, flags: list[str], expected_force: bool
    ) -> None:
        views = [_view("sp1", "Chill Vibes")]
        import_mock = AsyncMock(return_value=_empty_import_result())

        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_IMPORT_PATCH, import_mock),
        ):
            result = runner.invoke(app, ["playlist", "import", "Chill Vibes", *flags])

        assert result.exit_code == 0, result.output
        assert import_mock.await_args.kwargs["force"] is expected_force


class TestRefresh:
    """``refresh-spotify`` resolves a single ref and calls UC1 only."""

    def test_resolves_single_name_and_calls_refresh_uc(self) -> None:
        views = [_view("sp1", "Chill Vibes"), _view("sp2", "Workout")]
        refresh_mock = AsyncMock(
            return_value=RefreshConnectorPlaylistsResult(
                succeeded=["sp1"], skipped_unchanged=[], failed=[]
            )
        )

        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_REFRESH_PATCH, refresh_mock),
        ):
            result = runner.invoke(app, ["playlist", "refresh", "Chill Vibes"])

        assert result.exit_code == 0, result.output
        call_kwargs = refresh_mock.await_args.kwargs
        assert list(call_kwargs["connector_playlist_identifiers"]) == ["sp1"]
        assert call_kwargs["force"] is False
        assert "Traceback" not in result.output

    def test_refresh_flag_sets_force_true_on_uc(self) -> None:
        views = [_view("sp1", "Chill Vibes")]
        refresh_mock = AsyncMock(
            return_value=RefreshConnectorPlaylistsResult(
                succeeded=["sp1"], skipped_unchanged=[], failed=[]
            )
        )

        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_REFRESH_PATCH, refresh_mock),
        ):
            result = runner.invoke(
                app,
                ["playlist", "refresh", "Chill Vibes", "--refresh"],
            )

        assert result.exit_code == 0, result.output
        assert refresh_mock.await_args.kwargs["force"] is True

    def test_renders_per_item_failures_then_summary(self) -> None:
        # refresh-spotify renders failures through the same shared helper
        # as import-spotify (DUP-06 consolidation) — identical output shape.
        views = [_view("sp1", "Chill Vibes")]
        refresh_result = RefreshConnectorPlaylistsResult(
            succeeded=[],
            skipped_unchanged=[],
            failed=[
                RefreshFailure(
                    connector_playlist_identifier="sp1",
                    error=ValueError("cache refresh failed"),
                )
            ],
        )
        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_REFRESH_PATCH, AsyncMock(return_value=refresh_result)),
        ):
            result = runner.invoke(app, ["playlist", "refresh", "Chill Vibes"])

        assert result.exit_code == 0, result.output
        assert "Failed:" in result.output
        assert "cache refresh failed" in result.output
        assert "Traceback" not in result.output

    def test_unknown_ref_exits_with_error(self) -> None:
        views = [_view("sp1", "Chill Vibes")]

        with (
            patch(_LIST_PATCH, AsyncMock(return_value=_listing(views))),
            patch(_REFRESH_PATCH, AsyncMock()) as refresh_mock,
        ):
            result = runner.invoke(app, ["playlist", "refresh", "Nonexistent Playlist"])

        assert result.exit_code == 1
        assert "No playlist matching" in result.output
        refresh_mock.assert_not_called()
        assert "Traceback" not in result.output

    def test_missing_arg_errors_via_typer(self) -> None:
        result = runner.invoke(app, ["playlist", "refresh"])
        assert result.exit_code == 2  # Typer missing-arg exit
        assert "Traceback" not in result.output


class TestSyncLinkOutput:
    """``sync`` renders the unmatched count only when there is one."""

    @staticmethod
    def _result(*, unmatched: int):
        from src.application.use_cases.sync_playlist_link import SyncPlaylistLinkResult
        from src.domain.entities.playlist_link import PlaylistLink

        link = PlaylistLink(
            playlist_id=uuid7(),
            connector_name="spotify",
            connector_playlist_identifier="ext123",
        )
        return SyncPlaylistLinkResult(
            link=link, tracks_added=5, tracks_removed=2, tracks_unmatched=unmatched
        )

    def _invoke(self, sync_result):
        # run_async is the call-site bridge; close the coroutine to avoid an
        # "unawaited coroutine" warning, then return the canned result.
        def _fake_run_async(coro):
            coro.close()
            return sync_result

        with patch("src.interface.cli.playlist_commands.run_async", _fake_run_async):
            return runner.invoke(app, ["playlist", "sync", str(uuid4())])

    def test_shows_unmatched_when_present(self) -> None:
        result = self._invoke(self._result(unmatched=3))
        assert result.exit_code == 0, result.output
        assert "3 unmatched" in plain(result.output)
        assert "Traceback" not in result.output

    def test_omits_unmatched_when_zero(self) -> None:
        result = self._invoke(self._result(unmatched=0))
        assert result.exit_code == 0, result.output
        assert "unmatched" not in result.output


def _sync_result(*, added: int = 1, removed: int = 0, unmatched: int = 0):
    from src.application.use_cases.sync_playlist_link import SyncPlaylistLinkResult
    from src.domain.entities.playlist_link import PlaylistLink

    link = PlaylistLink(
        playlist_id=uuid7(), connector_name="spotify", connector_playlist_identifier="x"
    )
    return SyncPlaylistLinkResult(
        link=link,
        tracks_added=added,
        tracks_removed=removed,
        tracks_unmatched=unmatched,
    )


def _invoke_sync_capturing(args: list[str], *, result=None, raises=None):
    """Run ``playlist sync`` with the use case mocked, capturing the built command.

    Patches the use-case ``execute`` + the runner so the real command body runs
    (flag → Command mapping) without a DB. Returns ``(invoke_result, captured)``.
    """
    from src.application.use_cases.sync_playlist_link import SyncPlaylistLinkUseCase

    captured: dict[str, object] = {}

    async def _fake_execute(_self, command, _uow):
        captured["command"] = command
        if raises is not None:
            raise raises
        return result if result is not None else _sync_result()

    async def _fake_euc(factory, user_id=None):
        return await factory(AsyncMock())

    with (
        patch.object(SyncPlaylistLinkUseCase, "execute", _fake_execute),
        patch("src.application.runner.execute_use_case", _fake_euc),
    ):
        invoke_result = runner.invoke(app, ["playlist", "sync", *args])
    return invoke_result, captured


class TestSyncDirection:
    """``--direction`` changes the direction once, and names no service."""

    @pytest.mark.parametrize(
        ("flags", "expected"),
        [
            (["--direction", "pull"], SyncDirection.PULL),
            (["--direction", "push"], SyncDirection.PUSH),
            ([], None),
        ],
    )
    def test_it_overrides_the_links_own_direction(
        self, flags: list[str], expected: SyncDirection | None
    ) -> None:
        result, captured = _invoke_sync_capturing([str(uuid4()), *flags])
        assert result.exit_code == 0, result.output
        assert captured["command"].direction_override == expected

    def test_a_service_is_no_direction(self) -> None:
        result = runner.invoke(
            app, ["playlist", "sync", str(uuid4()), "--direction", "spotify"]
        )
        assert result.exit_code == 2
        assert "Traceback" not in result.output


class TestWhichService:
    """A command asks for the service only where there is a choice."""

    @pytest.fixture
    def importers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """ "newfm" lists playlists too."""
        service = FakePlaylistService(RemotePlaylists())
        registry = discover_connectors() | {"newfm": fake_playlists_config(service)}
        monkeypatch.setattr(discovery, "_connectors_cache", registry)

    @staticmethod
    def _browse(args: list[str], *connected: str):
        list_mock = AsyncMock(return_value=_listing([_view("p1", "Mix")]))
        with (
            patch(_LIST_PATCH, list_mock),
            patch(_CONNECTED_PATCH, AsyncMock(return_value=set(connected))),
        ):
            return runner.invoke(app, ["playlist", "browse", *args]), list_mock

    def test_the_only_one_that_lists_playlists_needs_no_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        registry = {"spotify": discover_connectors()["spotify"]}
        monkeypatch.setattr(discovery, "_connectors_cache", registry)

        result, listed = self._browse([])

        assert result.exit_code == 0, result.output
        assert listed.await_args.kwargs["connector_name"] == "spotify"

    @pytest.mark.usefixtures("importers")
    def test_the_only_connected_one_needs_no_name(self) -> None:
        result, listed = self._browse([], "newfm", "lastfm")

        assert result.exit_code == 0, result.output
        assert listed.await_args.kwargs["connector_name"] == "newfm"

    @pytest.mark.usefixtures("importers")
    def test_two_connected_ones_need_a_name(self) -> None:
        result, listed = self._browse([], "newfm", "spotify")

        assert result.exit_code == 2
        assert "--connector: newfm, spotify" in _on_one_line(result.output)
        listed.assert_not_awaited()

        named, listed = self._browse(["--connector", "newfm"], "newfm", "spotify")
        assert named.exit_code == 0, named.output
        assert listed.await_args.kwargs["connector_name"] == "newfm"

    def test_a_service_without_playlists_is_refused(self) -> None:
        result, listed = self._browse(["--connector", "lastfm"], "lastfm")

        assert result.exit_code == 2
        assert "Choose from: apple, spotify" in _on_one_line(result.output)
        listed.assert_not_awaited()


def _on_one_line(output: str) -> str:
    """The text of Typer's error panel, without its frame."""
    return " ".join(plain(output).replace("│", " ").split())


class TestSyncConfirm:
    """``--confirm`` and the destructive two-step (the CLI's 409 equivalent)."""

    def test_confirm_flag_sets_confirmed_true(self) -> None:
        result, captured = _invoke_sync_capturing([str(uuid4()), "--confirm"])
        assert result.exit_code == 0, result.output
        assert captured["command"].confirmed is True

    def test_without_confirm_is_false(self) -> None:
        _result, captured = _invoke_sync_capturing([str(uuid4())])
        assert captured["command"].confirmed is False

    def test_destructive_renders_warning_and_exits_1(self) -> None:
        from src.domain.exceptions import ConfirmationRequiredError

        exc = ConfirmationRequiredError(
            "This will remove 40 of 50 tracks. 10 will remain.",
            removals=40,
            total=50,
            remaining=10,
        )
        result, _captured = _invoke_sync_capturing([str(uuid4())], raises=exc)

        assert result.exit_code == 1
        assert "Destructive Sync" in result.output
        assert "40" in result.output
        assert "--confirm" in plain(result.output)  # the re-run hint
        assert "Traceback" not in result.output


class TestSyncPreviewRender:
    """``sync-preview`` renders the diff and surfaces the destructive warning."""

    @staticmethod
    def _preview(*, flagged: bool = False):
        from src.application.use_cases.preview_playlist_sync import (
            PreviewPlaylistSyncResult,
        )

        return PreviewPlaylistSyncResult(
            tracks_to_add=4,
            tracks_to_remove=40 if flagged else 1,
            tracks_unchanged=20,
            direction=SyncDirection.PULL,
            safety_flagged=flagged,
            safety_message="This will remove 40 of 50 tracks." if flagged else None,
        )

    def _invoke(self, preview, args: list[str]):
        def _fake_run_async(coro):
            coro.close()
            return preview

        with patch("src.interface.cli.playlist_commands.run_async", _fake_run_async):
            return runner.invoke(app, ["playlist", "sync-preview", *args])

    def test_renders_diff(self) -> None:
        result = self._invoke(self._preview(), [str(uuid4())])
        assert result.exit_code == 0, result.output
        output = plain(result.output)
        assert re.search(r"Direction:\s*pull\b", output)
        assert re.search(r"To add:\s*4\b", output)
        assert re.search(r"To remove:\s*1\b", output)
        assert re.search(r"Unchanged:\s*20\b", output)
        assert "--confirm" not in output

    def test_renders_safety_warning_when_flagged(self) -> None:
        result = self._invoke(self._preview(flagged=True), [str(uuid4())])
        assert result.exit_code == 0, result.output
        assert "remove 40 of 50" in result.output
        assert "--confirm" in plain(result.output)


class TestRepair:
    """``repair`` renders resolved / still-unresolved counts."""

    def _invoke(self, repaired: int, still_unresolved: int):
        from types import SimpleNamespace

        from src.application.use_cases.repair_unresolved_entries import (
            RepairUnresolvedEntriesResult,
        )

        def _fake_run_async(coro):
            coro.close()
            return RepairUnresolvedEntriesResult(
                repaired=repaired, still_unresolved=still_unresolved
            )

        with (
            patch(
                "src.interface.cli.playlist_commands.resolve_playlist_ref",
                return_value=SimpleNamespace(id=uuid7()),
            ),
            patch("src.interface.cli.playlist_commands.run_async", _fake_run_async),
        ):
            return runner.invoke(app, ["playlist", "repair", "My Playlist"])

    def test_nothing_to_repair(self) -> None:
        result = self._invoke(repaired=0, still_unresolved=0)
        assert result.exit_code == 0, result.output
        assert "Nothing to repair" in result.output

    def test_reports_repaired_and_remaining(self) -> None:
        result = self._invoke(repaired=3, still_unresolved=2)
        assert result.exit_code == 0, result.output
        assert "Repaired 3" in plain(result.output)
        assert "2 still unresolved" in result.output


class TestRemoveTracksPartialMatch:
    """``remove-tracks`` must surface refs that resolve but aren't in the playlist.

    A partial match used to print a success count that silently omitted the
    no-op refs; the command now warns, names the skipped tracks, and still
    exits 0 for the removals that did happen.
    """

    def test_warns_about_tracks_not_in_playlist(self) -> None:
        import asyncio
        from types import SimpleNamespace

        from src.domain.entities.playlist import Playlist, PlaylistEntry
        from tests.fixtures import make_track

        in_track = make_track(title="In Song")
        absent_track = make_track(title="Absent Song")
        # Loaded playlist contains only the first track; the second resolves fine
        # but isn't a member, so it should be reported as skipped.
        loaded = Playlist(
            name="My Playlist",
            entries=[PlaylistEntry(track=in_track)],
            user_id=TEST_USER_ID,
        )

        def _fake_run_async(coro):
            return asyncio.run(coro)

        def _resolve_track(ref: str, *, user_id: str):
            return in_track if ref == "InRef" else absent_track

        with (
            patch(
                "src.interface.cli.playlist_commands.get_cli_user_id",
                return_value="default",
            ),
            patch(
                "src.interface.cli.playlist_commands.resolve_playlist_ref",
                return_value=SimpleNamespace(id=uuid7(), name="My Playlist"),
            ),
            patch(
                "src.interface.cli.playlist_commands.resolve_track_ref",
                side_effect=_resolve_track,
            ),
            patch(
                "src.interface.cli.playlist_commands._load_playlist_entries",
                AsyncMock(return_value=loaded),
            ),
            patch(
                "src.application.runner.execute_use_case",
                AsyncMock(return_value=SimpleNamespace(removed=1)),
            ),
            patch("src.interface.cli.playlist_commands.run_async", _fake_run_async),
        ):
            result = runner.invoke(
                app,
                ["playlist", "remove-tracks", "My Playlist", "InRef", "AbsentRef"],
            )

        assert result.exit_code == 0, result.output
        assert "Traceback" not in result.output
        # The miss is named and flagged as skipped...
        assert "Absent Song" in result.output
        assert "skipped" in result.output.lower()
        # ...while the matched removal still reports success.
        assert "Removed 1 track" in plain(result.output)
