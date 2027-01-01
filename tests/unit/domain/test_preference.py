"""Tests for preference domain entities.

Validates PREFERENCE_ORDER ranking, the intentional absence of a preferred_at
default, the shared preference-change conflict rule, and the batch plan.
"""

from datetime import UTC, datetime
from uuid import uuid7

import pytest

from src.domain.entities.preference import (
    PREFERENCE_ORDER,
    PreferenceEvent,
    TrackPreference,
    plan_preference_changes,
    resolve_preference_change,
)


class TestPreferenceOrder:
    """PREFERENCE_ORDER: star > yah > hmm > skip > nah."""

    def test_full_ordering(self) -> None:
        sorted_states = sorted(PREFERENCE_ORDER, key=PREFERENCE_ORDER.__getitem__)
        assert sorted_states == ["nah", "skip", "hmm", "yah", "star"]


class TestTrackPreference:
    """TrackPreference construction and constraints."""

    def test_preferred_at_is_required(self) -> None:
        """preferred_at has no default — omitting it must raise TypeError."""
        with pytest.raises(TypeError):
            TrackPreference(  # type: ignore[call-arg]
                user_id="user1",
                track_id=uuid7(),
                state="yah",
                source="manual",
            )

    def test_updated_at_defaults_to_now_in_utc(self) -> None:
        before = datetime.now(UTC)
        pref = TrackPreference(
            user_id="user1",
            track_id=uuid7(),
            state="nah",
            source="service_import",
            preferred_at=datetime(2020, 1, 1, tzinfo=UTC),
        )
        after = datetime.now(UTC)

        assert before <= pref.updated_at <= after
        assert pref.updated_at.tzinfo == UTC


class TestPreferenceEvent:
    """PreferenceEvent construction for append-only event log."""

    def test_preferred_at_is_required(self) -> None:
        with pytest.raises(TypeError):
            PreferenceEvent(  # type: ignore[call-arg]
                user_id="user1",
                track_id=uuid7(),
                old_state=None,
                new_state="hmm",
                source="service_import",
            )


_RATED = datetime(2024, 5, 1, tzinfo=UTC)
_EARLIER = datetime(2024, 4, 1, tzinfo=UTC)
_LATER = datetime(2024, 6, 1, tzinfo=UTC)


class TestResolvePreferenceChange:
    """The one rule for every source of a rating."""

    def _applies(
        self,
        existing: tuple[str, str] | None,
        new: tuple[str, str],
        *,
        at: datetime = _LATER,
    ) -> bool:
        stored = existing and TrackPreference(
            user_id="u",
            track_id=uuid7(),
            state=existing[0],  # type: ignore[arg-type]
            source=existing[1],  # type: ignore[arg-type]
            preferred_at=_RATED,
        )
        return resolve_preference_change(
            stored or None,
            new[0],  # type: ignore[arg-type]
            new[1],  # type: ignore[arg-type]
            signal_at=at,
        )

    def test_no_existing_applies(self) -> None:
        assert self._applies(None, ("yah", "manual")) is True

    def test_same_state_same_source_skips(self) -> None:
        assert self._applies(("star", "manual"), ("star", "manual")) is False

    def test_manual_overrides_service_import(self) -> None:
        assert self._applies(("yah", "service_import"), ("nah", "manual")) is True

    def test_manual_choice_replaces_a_stronger_manual_choice(self) -> None:
        assert self._applies(("star", "manual"), ("yah", "manual")) is True

    def test_playlist_assignment_cannot_lower_its_own_preference(self) -> None:
        source = "playlist_assignment"
        assert self._applies(("star", source), ("yah", source)) is False

    def test_same_source_upgrade_allowed(self) -> None:
        source = "service_import"
        assert self._applies(("yah", source), ("star", source)) is True

    def test_same_source_downgrade_rejected(self) -> None:
        source = "service_import"
        assert self._applies(("star", source), ("yah", source)) is False

    @pytest.mark.parametrize(
        ("rated", "signal"),
        [
            ("hmm", ("yah", "service_import")),
            ("skip", ("yah", "service_import")),
            ("nah", ("yah", "service_import")),
            ("yah", ("star", "playlist_assignment")),
        ],
    )
    def test_new_signal_raises_a_rating_by_hand(
        self, rated: str, signal: tuple[str, str]
    ) -> None:
        assert self._applies((rated, "manual"), signal) is True

    @pytest.mark.parametrize("at", [_EARLIER, _RATED])
    @pytest.mark.parametrize("rated", ["nah", "skip"])
    def test_song_turned_down_since_the_signal_stays_so(
        self, rated: str, at: datetime
    ) -> None:
        new = ("yah", "service_import")
        assert self._applies((rated, "manual"), new, at=at) is False

    def test_hmm_by_hand_after_the_like_is_still_raised(self) -> None:
        new = ("yah", "service_import")
        assert self._applies(("hmm", "manual"), new, at=_EARLIER) is True

    @pytest.mark.parametrize("source", ["manual", "playlist_assignment"])
    def test_new_like_never_lowers_a_star(self, source: str) -> None:
        new = ("yah", "service_import")
        assert self._applies(("star", source), new) is False

    @pytest.mark.parametrize(
        ("rated", "new"),
        [("star", "yah"), ("star", "skip"), ("yah", "nah"), ("skip", "nah")],
    )
    def test_playlist_rule_never_lowers_a_rating_from_a_service(
        self, rated: str, new: str
    ) -> None:
        rule = (new, "playlist_assignment")
        assert self._applies((rated, "service_import"), rule) is False

    def test_same_rating_from_a_playlist_rule_changes_nothing(self) -> None:
        rule = ("yah", "playlist_assignment")
        assert self._applies(("yah", "service_import"), rule) is False

    def test_same_rating_by_hand_makes_it_the_users_own(self) -> None:
        assert self._applies(("yah", "service_import"), ("yah", "manual")) is True

    @pytest.mark.parametrize("rated", ["nah", "skip", "yah", "star"])
    def test_automatic_hmm_replaces_no_decision(self, rated: str) -> None:
        new = ("hmm", "playlist_assignment")
        assert self._applies((rated, "service_import"), new) is False

    @pytest.mark.parametrize("decision", ["nah", "skip", "yah", "star"])
    def test_any_decision_replaces_an_automatic_hmm(self, decision: str) -> None:
        existing = ("hmm", "playlist_assignment")
        assert self._applies(existing, (decision, "service_import")) is True

    @pytest.mark.parametrize("weaker", ["nah", "skip"])
    def test_a_playlist_rule_leaves_a_hmm_by_hand_alone(self, weaker: str) -> None:
        new = (weaker, "playlist_assignment")
        assert self._applies(("hmm", "manual"), new) is False


class TestPlanPreferenceChanges:
    """The preferences to store and the events to log for a batch."""

    def test_each_actual_change_has_one_event(self) -> None:
        new, lowered, cleared, same, never_set = (uuid7() for _ in range(5))
        formed = datetime(2024, 5, 1, tzinfo=UTC)
        existing = {
            track_id: TrackPreference(
                user_id="u",
                track_id=track_id,
                state="star",
                source="manual",
                preferred_at=datetime(2020, 1, 1, tzinfo=UTC),
            )
            for track_id in (lowered, cleared, same)
        }

        # The tracks that change nothing come first: they must not end the batch.
        to_set, events = plan_preference_changes(
            {
                never_set: (None, formed),
                same: ("star", formed),
                new: ("yah", formed),
                lowered: ("nah", formed),
                cleared: (None, formed),
            },
            existing,
            user_id="u",
            source="manual",
        )

        assert [
            (p.user_id, p.track_id, p.state, p.source, p.preferred_at) for p in to_set
        ] == [
            ("u", new, "yah", "manual", formed),
            ("u", lowered, "nah", "manual", formed),
        ]
        assert [
            (e.user_id, e.track_id, e.old_state, e.new_state, e.source, e.preferred_at)
            for e in events
        ] == [
            ("u", new, None, "yah", "manual", formed),
            ("u", lowered, "star", "nah", "manual", formed),
            ("u", cleared, "star", None, "manual", formed),
        ]

    def test_a_signal_without_a_date_is_stored_as_of_now(self) -> None:
        song = uuid7()
        before = datetime.now(UTC)

        [rating], [event] = plan_preference_changes(
            {song: ("yah", None)}, {}, user_id="u", source="service_import"
        )

        assert before <= rating.preferred_at <= datetime.now(UTC)
        assert event.preferred_at == rating.preferred_at

    @pytest.mark.parametrize(
        ("undated_since", "applies"),
        [(None, False), (_EARLIER, False), (_RATED, False), (_LATER, True)],
    )
    def test_a_signal_without_a_date_raises_only_an_older_nah(
        self, undated_since: datetime | None, applies: bool
    ) -> None:
        song = uuid7()
        nah = TrackPreference(
            user_id="u",
            track_id=song,
            state="nah",
            source="manual",
            preferred_at=_RATED,
        )

        to_set, events = plan_preference_changes(
            {song: ("yah", None)},
            {song: nah},
            user_id="u",
            source="playlist_assignment",
            undated_since=undated_since,
        )

        assert [p.state for p in to_set] == (["yah"] if applies else [])
        assert len(events) == applies
