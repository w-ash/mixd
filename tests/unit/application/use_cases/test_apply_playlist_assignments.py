"""Unit tests for the edges of a run of the playlist rules.

What a run does to ratings and tags is in
``tests/integration/use_cases/test_playlist_rules.py``.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid7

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
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import ConnectorAuthRequiredError
from tests.fixtures import (
    make_connector_playlist,
    make_connector_playlist_item,
    make_mock_uow_with_connector,
    make_track,
)

_CMD = ApplyPlaylistAssignmentsCommand(user_id="default", service="spotify")


def _with_rule(playlist: ConnectorPlaylist):
    """A Star rule on the playlist."""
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
    rules.list_for_connector_playlist.return_value = [rule]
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
    songs = uow.get_connector_repository()
    songs.find_tracks_by_connectors.return_value = {("spotify", "sp_t"): track}
    songs.find_track_ids.return_value = {"sp_t": track.id}

    result = await ApplyPlaylistAssignmentsUseCase().execute(_CMD, uow)

    assert result.preferences_applied == 1
    added = uow.get_preference_repository().add_first_preferences.call_args
    [rating] = added.args[0]
    assert (rating.track_id, rating.state) == (track.id, "star")
    assert rating.preferred_at == rated_at


async def test_a_playlist_whose_songs_are_withheld_is_skipped() -> None:
    """That is no run. The reason is the service's, so the run's record gives it."""
    playlist = evolve(_playlist([]), tracks_known=False)
    uow, _ = _with_rule(playlist)

    result = await ApplyPlaylistAssignmentsUseCase().execute(_CMD, uow)

    assert [f.connector_playlist_identifier for f in result.skipped] == [
        playlist.connector_playlist_identifier
    ]
    uow.get_playlist_assignment_repository().record_run.assert_not_called()
    uow.get_checkpoint_repository().save_sync_checkpoint.assert_not_called()


async def test_a_dead_sign_in_ends_the_run_and_changes_nothing() -> None:
    uow, connector = _with_rule(_playlist([]))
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
