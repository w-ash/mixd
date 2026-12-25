"""Unit tests for the sync targets that the connectors' capabilities give.

Which of them a user may schedule is narrower than what the scheduler can run.
The gap between the two is load-bearing, so it is asserted directly.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from src.application.services import play_poll_policy
from src.application.use_cases._shared import sync_targets as sync_targets_module
from src.application.use_cases._shared.sync_targets import (
    PollClaim,
    PollOutcome,
    SyncOptions,
    TriggerContext,
    derive_sync_targets,
    sync_target_label,
    sync_targets,
    user_schedulable_targets,
    validate_sync_target,
)
from src.domain.entities.connector import ConnectorDescriptor
from src.domain.repositories.play import PlayImportRequest

_PLAY_POLL = "spotify:plays"


def _connector(name: str = "newfm", **facts) -> ConnectorDescriptor:
    return ConnectorDescriptor(
        name=name,
        display_name="New FM",
        category="streaming",
        auth_method="oauth",
        **facts,
    )


class TestDerivation:
    def test_a_capability_is_all_that_a_target_needs(self) -> None:
        targets = derive_sync_targets([
            _connector(capabilities=frozenset({"likes_import", "track_enrichment"}))
        ])

        assert {name: spec.label for name, spec in targets.items()} == {
            "newfm:likes": "New FM likes"
        }

    def test_import_and_export_of_one_service_are_two_targets(self) -> None:
        targets = derive_sync_targets([
            _connector(capabilities=frozenset({"likes_import", "likes_export"}))
        ])

        assert {name: spec.kind for name, spec in targets.items()} == {
            "newfm:likes": "likes",
            "newfm:likes_export": "likes_export",
        }

    def test_a_target_takes_the_modes_and_the_note_of_its_connector(self) -> None:
        [spec] = derive_sync_targets([
            _connector(
                capabilities=frozenset({"history_import_api", "history_import_file"}),
                import_modes=("full", "incremental", "file"),
                capability_notes={"history_import_api": "It keeps 50 plays."},
            )
        ]).values()

        # A file is uploaded: nothing can ask a sync for it.
        assert spec.modes == ("full", "incremental")
        assert spec.note == "It keeps 50 plays."

    async def test_every_kind_runs_for_the_service_of_its_target(self) -> None:
        targets = derive_sync_targets([
            _connector(
                capabilities=frozenset({
                    "history_import_api",
                    "likes_import",
                    "likes_export",
                }),
                import_modes=("incremental",),
            )
        ])
        with (
            patch.object(sync_targets_module, "run_import", AsyncMock()) as plays,
            patch.object(sync_targets_module, "run_likes_import", AsyncMock()) as likes,
            patch.object(sync_targets_module, "run_loves_export", AsyncMock()) as loves,
        ):
            await targets["newfm:plays"].run("u1")
            await targets["newfm:likes"].run("u1", SyncOptions(limit=5, force=True))
            await targets["newfm:likes_export"].run("u1", SyncOptions(limit=7))

        assert plays.await_args.args == ("u1", "newfm", PlayImportRequest())
        assert likes.await_args.kwargs | {"progress_emitter": None} == {
            "connector": "newfm",
            "max_imports": 5,
            "force": True,
            "progress_emitter": None,
        }
        assert loves.await_args.kwargs["connector"] == "newfm"
        assert loves.await_args.kwargs["max_exports"] == 7


class TestOptions:
    @pytest.mark.parametrize(
        ("target", "options", "refusal"),
        [
            ("spotify:likes", SyncOptions(mode="full"), "takes no mode"),
            ("lastfm:likes_export", SyncOptions(force=True), "takes no force"),
            ("spotify:plays", SyncOptions(mode="full"), "takes no mode 'full'"),
            # What an import of plays can be told differs by service.
            ("apple:plays", SyncOptions(limit=10), "takes no limit"),
            ("lastfm:plays", SyncOptions(limit=10), "takes no limit"),
        ],
    )
    def test_an_option_that_would_do_nothing_is_refused(
        self, target: str, options: SyncOptions, refusal: str
    ) -> None:
        # A dropped option would let a card promise what the run doesn't do.
        with pytest.raises(ValueError, match=refusal):
            sync_targets()[target].check(options)


class TestValidateSyncTarget:
    def test_valid_targets_accepted(self) -> None:
        for target in (
            "lastfm:plays",
            "spotify:likes",
            "lastfm:likes_export",
            "apple:plays",
        ):
            assert validate_sync_target(target) == target

    def test_self_managed_target_is_not_user_schedulable(self) -> None:
        """The play poller is dispatchable but must stay off the cadence surfaces.

        There is one schedule row per (user, sync_target), so letting a user
        upsert this one through the generic daily/weekly picker would overwrite
        the adaptive interval with a fixed cadence and silently switch the
        backoff off. Rejecting it here is what makes the API return 400 and
        keeps it out of the assistant's tool enums.
        """
        with pytest.raises(ValueError, match="unknown sync target"):
            validate_sync_target(_PLAY_POLL)

    def test_unknown_connector_rejected(self) -> None:
        with pytest.raises(ValueError, match="unknown sync target"):
            validate_sync_target("applemusic:likes")


class TestDispatchableVersusSchedulable:
    def test_play_poll_is_dispatchable(self) -> None:
        # The scheduler must still be able to run it — only the *user-facing*
        # cadence surfaces are closed off.
        assert _PLAY_POLL in sync_targets()
        assert _PLAY_POLL not in user_schedulable_targets()

    async def test_play_poll_hooks_delegate_to_the_poll_policy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Supplied as a pair; one without the other would either never claim the
        # lease or never release it. Each hook must reach its own policy half.
        claim = PollClaim(granted=False, veto_reason="backing off")
        begin = AsyncMock(return_value=claim)
        finish = AsyncMock()
        monkeypatch.setattr(play_poll_policy, "try_begin_poll", begin)
        monkeypatch.setattr(play_poll_policy, "finish_poll", finish)
        context = TriggerContext(
            user_id="u1", trigger="schedule", now=datetime(2025, 1, 1, tzinfo=UTC)
        )
        outcome = PollOutcome(context=context, claim=claim, succeeded=True)
        spec = sync_targets()[_PLAY_POLL]

        assert spec.try_begin_poll is not None
        assert spec.finish_poll is not None
        assert await spec.try_begin_poll(context) is claim
        await spec.finish_poll(outcome)

        begin.assert_awaited_once_with(context)
        finish.assert_awaited_once_with(outcome)

    def test_only_plays_are_polled(self) -> None:
        targets = derive_sync_targets([
            _connector(
                capabilities=frozenset({"history_import_api", "likes_import"}),
                import_modes=("incremental",),
                supports_play_polling=True,
            )
        ])

        assert targets["newfm:plays"].try_begin_poll is not None
        assert targets["newfm:likes"].try_begin_poll is None
        assert targets["newfm:likes"].user_schedulable is True

    def test_apple_plays_is_plain_schedulable_without_poll_hooks(self) -> None:
        """The adaptive poll policy hardcodes Spotify and Last.fm, so Apple's
        plays have an ordinary cadence that the user sets."""
        spec = sync_targets()["apple:plays"]
        assert spec.user_schedulable is True
        assert spec.try_begin_poll is None
        assert spec.finish_poll is None

    def test_self_managed_target_still_has_a_label(self) -> None:
        # Its schedule row is real and appears in listings, so a raw id would
        # leak into the UI.
        assert sync_target_label(_PLAY_POLL) == "Spotify plays"

    def test_unknown_target_falls_back_to_its_id(self) -> None:
        assert sync_target_label("applemusic:likes") == "applemusic:likes"
