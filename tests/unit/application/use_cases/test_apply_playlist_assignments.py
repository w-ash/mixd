"""Unit tests for the edges of a run of the playlist rules.

What a run does to ratings and tags is in
``tests/integration/use_cases/test_playlist_rules.py``.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid7

from attrs import evolve
import pytest

from src.application.services.connector_playlist_sync_service import RefreshFailure
from src.application.services.operation_outcome import audit_outcome, failure_issues
from src.application.use_cases.apply_playlist_assignments import (
    ApplyPlaylistAssignmentsCommand,
    ApplyPlaylistAssignmentsResult,
    ApplyPlaylistAssignmentsUseCase,
    apply_to_operation_result,
)
from src.domain.entities import ConnectorPlaylist
from src.domain.entities.playlist_assignment import (
    PlaylistAssignment,
    PlaylistAssignmentMember,
)
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import ConnectorAuthRequiredError
from tests.fixtures import (
    make_connector_playlist,
    make_connector_playlist_item,
    make_mock_uow_with_connector,
    make_track,
)

_CMD = ApplyPlaylistAssignmentsCommand(user_id="default", service="spotify")


def _with_rule(playlist: ConnectorPlaylist, *members: UUID):
    """A Star rule on the playlist that has handled these songs before."""
    uow, connector = make_mock_uow_with_connector()
    playlists = uow.get_connector_playlist_repository()
    playlists.get_identifiers.return_value = {
        playlist.id: playlist.connector_playlist_identifier
    }
    playlists.upsert_model.side_effect = lambda cp, **_: cp
    playlists.entries_written.return_value = None
    rule = PlaylistAssignment(
        user_id="default",
        connector_playlist_id=playlist.id,
        action_type="set_preference",
        action_value="star",
    )
    rules = uow.get_playlist_assignment_repository()
    rules.list_for_user.return_value = [rule]
    rules.get_members_for_assignments.return_value = {
        rule.id: [
            PlaylistAssignmentMember(
                user_id="default", assignment_id=rule.id, track_id=track_id
            )
            for track_id in members
        ]
    }
    uow.get_like_repository().get_likes.return_value = []
    uow.get_preference_repository().get_preferences.return_value = {}
    connector.get_playlist.return_value = playlist
    return uow, connector


def _playlist(dates: Sequence[str | None]) -> ConnectorPlaylist:
    """One song, once for each date."""
    items = [
        make_connector_playlist_item("sp_t", position, added_at=date)
        for position, date in enumerate(dates)
    ]
    return make_connector_playlist(items, id=uuid7())


@pytest.mark.parametrize(
    ("dates", "rated_at"),
    [
        (["2025-03-01T00:00:00Z"], datetime(2025, 3, 1, tzinfo=UTC)),
        # It was last added at the later date.
        (
            ["2025-06-01T00:00:00Z", None, "2025-03-01T00:00:00Z"],
            datetime(2025, 6, 1, tzinfo=UTC),
        ),
    ],
)
async def test_the_rating_has_the_date_when_the_song_was_added(
    dates: list[str | None], rated_at: datetime
) -> None:
    uow, _ = _with_rule(_playlist(dates))
    track = make_track(id=uuid7(), album_id=uuid7())
    uow.get_connector_repository().find_tracks_by_connectors.return_value = {
        ("spotify", "sp_t"): track
    }

    result = await ApplyPlaylistAssignmentsUseCase().execute(_CMD, uow)

    assert result.preferences_applied == 1
    [rating] = uow.get_preference_repository().set_preferences.call_args.args[0]
    assert (rating.track_id, rating.state) == (track.id, "star")
    assert rating.preferred_at == rated_at


@pytest.mark.parametrize(
    "answer",
    [{"tracks_known": False}, {"tracks_known": False, "maybe_empty": True}],
    ids=["withheld", "maybe empty"],
)
async def test_no_songs_is_not_an_empty_playlist(answer: dict[str, bool]) -> None:
    """The service shows none, and doesn't say that there are none."""
    playlist = evolve(_playlist([]), **answer)
    uow, _ = _with_rule(playlist, uuid7())

    result = await ApplyPlaylistAssignmentsUseCase().execute(_CMD, uow)

    assert [f.connector_playlist_identifier for f in result.skipped] == [
        playlist.connector_playlist_identifier
    ]
    rules = uow.get_playlist_assignment_repository()
    [ran] = [call.args[0] for call in rules.record_run.await_args_list]
    assert ran == []
    uow.get_checkpoint_repository().save_sync_checkpoint.assert_not_called()


async def test_a_rule_on_a_playlist_that_never_had_songs_can_wait_for_them() -> None:
    uow, _ = _with_rule(evolve(_playlist([]), tracks_known=False, maybe_empty=True))

    result = await ApplyPlaylistAssignmentsUseCase().execute(_CMD, uow)

    assert list(result.skipped) == []
    assert result.assignments_processed == 1


async def test_a_dead_sign_in_ends_the_run_and_changes_nothing() -> None:
    uow, connector = _with_rule(_playlist([]), uuid7())
    connector.get_playlist.side_effect = ConnectorAuthRequiredError(
        "spotify", "reconnect", label="Spotify"
    )

    with pytest.raises(ConnectorAuthRequiredError):
        _ = await ApplyPlaylistAssignmentsUseCase().execute(_CMD, uow)

    uow.commit.assert_not_awaited()


def test_a_run_records_each_skipped_playlist() -> None:
    result = apply_to_operation_result(
        ApplyPlaylistAssignmentsResult(
            assignments_processed=1,
            skipped=[
                RefreshFailure(
                    connector_playlist_identifier=ConnectorPlaylistIdentifier("sp1"),
                    error=ValueError("no access"),
                )
            ],
        )
    )

    status, counts = audit_outcome(result)
    assert status == "partial"
    assert counts is not None
    assert (counts["assignments_processed"], counts["errors"]) == (1, 1)
    assert failure_issues(result) == [
        {"connector_playlist_identifier": "sp1", "message": "no access"}
    ]
