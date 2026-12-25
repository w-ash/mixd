"""Unit tests for LastFMOperations.batch_get_track_info.

Verifies the bounded fan-out batch: result shape keyed by track id,
filtering of tracks with no Last.fm match, progress callback counts,
and empty input.
"""

from unittest.mock import AsyncMock, MagicMock

from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.connectors.lastfm.conversions import LastFMTrackInfo
from src.infrastructure.connectors.lastfm.models import LastFMAPIError
from src.infrastructure.connectors.lastfm.operations import LastFMOperations
from tests.fixtures import make_tracks


def _client_echoing_titles(*, unmatched_titles: frozenset[str] = frozenset()):
    """Client whose track.getInfo answers every lookup but the unmatched ones."""

    async def _get_info(artist: str, title: str) -> LastFMTrackInfo | None:
        if title in unmatched_titles:
            return None
        return LastFMTrackInfo(lastfm_title=title, lastfm_artist_name=artist)

    client = MagicMock()
    client.get_track_info_comprehensive = AsyncMock(side_effect=_get_info)
    return client


class TestBatchGetTrackInfoHappyPath:
    async def test_results_keyed_by_track_id(self):
        tracks = make_tracks(count=3)

        operations = LastFMOperations(client=_client_echoing_titles())
        results = await operations.batch_get_track_info(tracks)

        assert set(results.found) == {track.id for track in tracks}
        for track in tracks:
            assert results.found[track.id].lastfm_title == track.title

    async def test_progress_callback_counts_every_track(self):
        tracks = make_tracks(count=3)
        calls: list[tuple[int, int, str]] = []

        async def callback(completed: int, total: int, message: str) -> None:
            calls.append((completed, total, message))

        operations = LastFMOperations(client=_client_echoing_titles())
        _ = await operations.batch_get_track_info(tracks, progress_callback=callback)

        assert sorted(c[0] for c in calls) == [1, 2, 3]
        for completed, total, message in calls:
            assert total == 3
            assert f"{completed}/3" in message


class TestBatchGetTrackInfoEdgeCases:
    async def test_unmatched_tracks_absent_from_results(self):
        tracks = make_tracks(count=2)
        matched_id = tracks[0].id

        operations = LastFMOperations(
            client=_client_echoing_titles(unmatched_titles=frozenset({tracks[1].title}))
        )
        results = await operations.batch_get_track_info(tracks)

        assert set(results.found) == {matched_id}
        assert results.unanswered == frozenset()

    async def test_a_song_whose_lookup_failed_is_unanswered_and_stops_no_other(self):
        failing, found = make_tracks(count=2)
        client = _client_echoing_titles()
        echo = client.get_track_info_comprehensive.side_effect

        async def _get_info(artist: str, title: str) -> LastFMTrackInfo | None:
            if title == failing.title:
                raise LastFMAPIError(11, "Service Offline - Try again later")
            return await echo(artist, title)

        client.get_track_info_comprehensive.side_effect = _get_info

        results = await LastFMOperations(client=client).batch_get_track_info([
            failing,
            found,
        ])

        assert set(results.found) == {found.id}
        assert results.unanswered == {failing.id}

    async def test_without_an_api_key_nothing_is_answered(self):
        [song] = make_tracks(count=1)
        client = MagicMock(is_configured=False)

        results = await LastFMOperations(client=client).batch_get_track_info([song])

        assert results.unanswered == {song.id}

    async def test_nothing_asked_is_nothing_answered(self):
        operations = LastFMOperations(client=MagicMock())

        assert await operations.batch_get_track_info([]) == BatchAnswers()
