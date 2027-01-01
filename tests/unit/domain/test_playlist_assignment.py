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
    validate_action_value,
)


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

    @pytest.mark.parametrize(
        ("handled_date", "entry_date", "again"),
        [
            (3, 4, True),
            (3, 3, False),
            (3, 2, False),
            # Without a date the entry can be the one that was handled.
            (3, None, False),
            # No date then, and one now: only what came after the rule's run is new.
            (None, 9, False),
            (None, 11, True),
            (None, None, False),
        ],
    )
    def test_only_a_later_date_says_that_a_song_was_added_again(
        self, handled_date: int | None, entry_date: int | None, again: bool
    ) -> None:
        def day(number: int | None) -> datetime | None:
            return None if number is None else datetime(2026, 3, number, tzinfo=UTC)

        member = PlaylistAssignmentMember(
            user_id="u",
            assignment_id=uuid7(),
            track_id=uuid7(),
            synced_at=datetime(2026, 3, 10, tzinfo=UTC),
            added_at=day(handled_date),
        )

        assert member.was_added_again(day(entry_date)) is again
