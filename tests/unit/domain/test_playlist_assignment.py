"""Unit tests for PlaylistAssignment domain entity + validator.

Pure-function tests: constructor validation, ``create()`` normalization,
invalid input rejection. No I/O, no mocks.
"""

from datetime import UTC, datetime
from uuid import uuid7

import pytest

from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
    plan_ratings_after_leaving,
    validate_action_value,
)
from src.domain.entities.preference import TrackPreference


class TestValidateActionValue:
    def test_valid_preference_states(self) -> None:
        for state in ("hmm", "nah", "yah", "star"):
            assert validate_action_value("set_preference", state) == state

    def test_invalid_preference_rejected(self) -> None:
        with pytest.raises(ValueError, match="must be one of"):
            validate_action_value("set_preference", "love")

    def test_tag_normalized(self) -> None:
        assert validate_action_value("add_tag", "Mood:Chill") == "mood:chill"
        assert (
            validate_action_value("add_tag", "  CONTEXT:Workout  ") == "context:workout"
        )

    def test_invalid_tag_rejected(self) -> None:
        with pytest.raises(ValueError):
            validate_action_value("add_tag", "mood/chill")


class TestConstructor:
    def test_non_canonical_tag_normalized_on_construct(self) -> None:
        """Direct construction normalizes the same way ``create()`` does, so
        CLI / migration callers that bypass ``create()`` still produce a
        valid entity rather than persisting un-normalized input."""
        assignment = PlaylistAssignment(
            user_id="u",
            connector_playlist_id=uuid7(),
            action_type="add_tag",
            action_value="Mood:Chill",
        )
        assert assignment.action_value == "mood:chill"

    def test_invalid_preference_via_construct_raises(self) -> None:
        with pytest.raises(ValueError, match="must be one of"):
            PlaylistAssignment(
                user_id="u",
                connector_playlist_id=uuid7(),
                action_type="set_preference",
                action_value="love",
            )


class TestCreateClassmethod:
    def test_normalizes_tag_from_raw(self) -> None:
        cpid = uuid7()
        assignment = PlaylistAssignment.create(
            user_id="u",
            connector_playlist_id=cpid,
            action_type="add_tag",
            raw_action_value="Mood:Chill",
        )
        assert assignment.action_value == "mood:chill"
        assert assignment.connector_playlist_id == cpid

    def test_validates_preference_from_raw(self) -> None:
        assignment = PlaylistAssignment.create(
            user_id="u",
            connector_playlist_id=uuid7(),
            action_type="set_preference",
            raw_action_value="star",
        )
        assert assignment.action_value == "star"

    def test_invalid_preference_raises(self) -> None:
        with pytest.raises(ValueError):
            PlaylistAssignment.create(
                user_id="u",
                connector_playlist_id=uuid7(),
                action_type="set_preference",
                raw_action_value="superfan",
            )


class TestPlaylistAssignmentMember:
    def test_synced_at_defaults_to_now_in_utc(self) -> None:
        before = datetime.now(UTC)
        member = PlaylistAssignmentMember(
            user_id="u", assignment_id=uuid7(), track_id=uuid7()
        )
        after = datetime.now(UTC)

        assert before <= member.synced_at <= after
        assert member.synced_at.tzinfo == UTC


_NOW = datetime(2026, 12, 28, tzinfo=UTC)
_LIKED = datetime(2020, 5, 1, tzinfo=UTC)
_BY_HAND = datetime(2024, 1, 1, tzinfo=UTC)
_HANDLED = datetime(2025, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("rated", "left", "held", "by_hand", "liked", "after"),
    [
        pytest.param(
            ("star", "playlist_assignment"),
            {"star"},
            ("hmm", _HANDLED),
            None,
            ("yah", _LIKED),
            ("yah", "service_import", _LIKED),
            id="a like goes before hmm",
        ),
        pytest.param(
            ("star", "playlist_assignment"),
            {"star"},
            ("hmm", _HANDLED),
            ("skip", _BY_HAND),
            ("yah", _LIKED),
            ("skip", "manual", _BY_HAND),
            id="the user's own goes before hmm and a like",
        ),
        pytest.param(
            ("star", "playlist_assignment"),
            {"star"},
            ("nah", _HANDLED),
            ("yah", _BY_HAND),
            ("yah", _LIKED),
            ("nah", "playlist_assignment", _HANDLED),
            id="another rule goes before the user's own and a like",
        ),
        pytest.param(
            ("star", "playlist_assignment"),
            {"yah"},
            None,
            ("yah", _BY_HAND),
            None,
            None,
            id="a removed rule gave the star",
        ),
        pytest.param(
            ("star", "playlist_assignment"),
            {"star", "yah"},
            ("star", _HANDLED),
            ("yah", _BY_HAND),
            ("yah", _LIKED),
            None,
            id="another rule gives the same",
        ),
        pytest.param(
            ("star", "service_import"),
            {"star"},
            None,
            ("yah", _BY_HAND),
            None,
            None,
            id="a service gave the star",
        ),
    ],
)
def test_the_rating_of_a_song_that_left(
    rated, left, held, by_hand, liked, after
) -> None:
    song = uuid7()
    current = TrackPreference(
        user_id="u",
        track_id=song,
        state=rated[0],
        source=rated[1],
        preferred_at=_HANDLED,
    )

    to_set, events = plan_ratings_after_leaving(
        {song: left},
        {song: current},
        held={song: held} if held else {},
        by_hand={song: by_hand} if by_hand else {},
        liked={song: liked} if liked else {},
        user_id="u",
        now=_NOW,
    )

    assert [(p.state, p.source, p.preferred_at) for p in to_set] == (
        [after] if after else []
    )
    assert [(e.old_state, e.new_state) for e in events] == (
        [(rated[0], after[0])] if after else []
    )
