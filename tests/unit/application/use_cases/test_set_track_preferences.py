"""Unit tests for SetTrackPreferencesUseCase.

A mock UoW checks what the use case writes: which changes apply, one event per
actual change, and nothing at all when a track is not the user's.
"""

from datetime import UTC, datetime
from uuid import UUID, uuid7

import pytest

from src.application.use_cases.set_track_preferences import (
    PreferenceChange,
    PreferenceOutcome,
    SetTrackPreferencesCommand,
    SetTrackPreferencesUseCase,
)
from src.domain.entities.preference import TrackPreference
from src.domain.exceptions import NotFoundError
from tests.fixtures import make_mock_uow, make_track_preference

_CHOSEN_AT = datetime(2024, 10, 1, tzinfo=UTC)


def _cmd(
    *changes: tuple[UUID, str | None], source: str = "manual"
) -> SetTrackPreferencesCommand:
    return SetTrackPreferencesCommand(
        user_id="default",
        changes=[PreferenceChange(track_id=tid, state=state) for tid, state in changes],
        source=source,
        preferred_at=_CHOSEN_AT,
    )


def _uow(*existing: TrackPreference, owned: set[UUID]):
    """A UoW whose user owns ``owned`` and has the ``existing`` preferences."""
    uow = make_mock_uow()
    uow.get_track_repository().find_owned_ids.side_effect = [owned]
    uow.get_preference_repository().get_preferences.return_value = {
        p.track_id: p for p in existing
    }
    return uow


def _written(uow) -> list[tuple[UUID, str, str, datetime]]:
    """Every preference passed to set_preferences."""
    return [
        (p.track_id, p.state, p.source, p.preferred_at)
        for call in uow.get_preference_repository().set_preferences.call_args_list
        for p in call.args[0]
    ]


def _events(uow) -> list[tuple[UUID, str | None, str | None, datetime]]:
    """Every event passed to add_events."""
    return [
        (e.track_id, e.old_state, e.new_state, e.preferred_at)
        for call in uow.get_preference_repository().add_events.call_args_list
        for e in call.args[0]
    ]


class TestMixedBatch:
    async def test_sets_lowers_clears_and_skips_in_one_transaction(self) -> None:
        new, lowered, cleared, same, never_set = (uuid7() for _ in range(5))
        uow = _uow(
            make_track_preference(track_id=lowered, state="star"),
            make_track_preference(track_id=cleared, state="nah"),
            make_track_preference(track_id=same, state="hmm"),
            owned={new, lowered, cleared, same, never_set},
        )

        result = await SetTrackPreferencesUseCase().execute(
            _cmd(
                (new, "star"),
                (lowered, "yah"),
                (cleared, None),
                (same, "hmm"),
                (never_set, None),
            ),
            uow,
        )

        assert result.changed_count == 3
        assert result.outcomes == [
            PreferenceOutcome(track_id=new, state="star", changed=True),
            PreferenceOutcome(track_id=lowered, state="yah", changed=True),
            PreferenceOutcome(track_id=cleared, state=None, changed=True),
            PreferenceOutcome(track_id=same, state="hmm", changed=False),
            PreferenceOutcome(track_id=never_set, state=None, changed=False),
        ]
        assert _written(uow) == [
            (new, "star", "manual", _CHOSEN_AT),
            (lowered, "yah", "manual", _CHOSEN_AT),
        ]
        prefs = uow.get_preference_repository()
        prefs.set_preferences.assert_awaited_once()
        prefs.remove_preferences.assert_awaited_once_with([cleared], user_id="default")
        assert _events(uow) == [
            (new, None, "star", _CHOSEN_AT),
            (lowered, "star", "yah", _CHOSEN_AT),
            (cleared, "nah", None, _CHOSEN_AT),
        ]
        uow.commit.assert_awaited_once_with()

    async def test_last_change_wins_for_a_repeated_track(self) -> None:
        track_id = uuid7()
        uow = _uow(owned={track_id})

        result = await SetTrackPreferencesUseCase().execute(
            _cmd((track_id, "star"), (track_id, "nah")), uow
        )

        assert result.outcomes == [
            PreferenceOutcome(track_id=track_id, state="nah", changed=True)
        ]
        assert _written(uow) == [(track_id, "nah", "manual", _CHOSEN_AT)]
        assert _events(uow) == [(track_id, None, "nah", _CHOSEN_AT)]


class TestNothingToWrite:
    async def test_unchanged_batch_writes_and_logs_nothing(self) -> None:
        track_id = uuid7()
        uow = _uow(
            make_track_preference(track_id=track_id, state="star"), owned={track_id}
        )

        result = await SetTrackPreferencesUseCase().execute(
            _cmd((track_id, "star")), uow
        )

        assert result.changed_count == 0
        assert _written(uow) == []
        assert _events(uow) == []

    async def test_refused_import_reports_the_stored_state(self) -> None:
        """The priority matrix is domain-tested; here the refusal is reported."""
        track_id = uuid7()
        uow = _uow(
            make_track_preference(track_id=track_id, state="nah"), owned={track_id}
        )

        result = await SetTrackPreferencesUseCase().execute(
            _cmd((track_id, "star"), source="service_import"), uow
        )

        assert result.outcomes == [
            PreferenceOutcome(track_id=track_id, state="nah", changed=False)
        ]
        assert _written(uow) == []

    async def test_one_track_not_owned_rejects_the_whole_batch(self) -> None:
        mine, not_mine = uuid7(), uuid7()
        uow = _uow(owned={mine})

        with pytest.raises(NotFoundError, match=str(not_mine)):
            await SetTrackPreferencesUseCase().execute(
                _cmd((mine, "star"), (not_mine, "star")), uow
            )

        assert _written(uow) == []
        assert _events(uow) == []
        uow.commit.assert_not_awaited()
