"""Tests for enricher workflow nodes.

Covers the liked status, and the registration and config builders of
enricher.preferences, enricher.tags and enricher.artist_favorites. Their execution
is covered at the use-case layer (test_enrich_tracks_use_case.py).
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from src.application.connector_protocols import LikesChecker
from src.application.use_cases.enrich_tracks import EnrichmentConfig

# Importing the node catalog runs @node(...) decorators that register every
# workflow node type — required for get_node() to resolve the new entries.
from src.application.workflows.nodes import catalog
from src.application.workflows.nodes.factories import (
    static_enrichment_config,
)
from src.application.workflows.nodes.registry import get_node
from src.domain.entities.track import Track, TrackList
from src.infrastructure.connectors.discovery import describe_connector
from tests.fixtures import TEST_USER_ID, make_mock_uow, make_track, make_tracks


async def _check_likes(
    *tracks: Track, answers: dict[UUID, bool], stored: tuple[UUID, ...] = ()
) -> tuple[TrackList, MagicMock]:
    """Run the node of Spotify, which gives these answers. Gives the UoW too."""
    uow = make_mock_uow()
    uow.get_like_repository().get_liked_status_batch = AsyncMock(
        side_effect=lambda ids, services, *, user_id: {
            song: {"spotify"} for song in stored if song in ids
        }
    )
    checker = AsyncMock(spec=LikesChecker)
    checker.check_likes.return_value = answers

    async def on_the_uow(work):
        await work(uow)

    workflow = MagicMock(user_id=TEST_USER_ID, execute_service=on_the_uow)
    workflow.connectors.describe.return_value = describe_connector("spotify")
    workflow.connectors.get_connector.return_value = checker

    enrich, _ = get_node("enricher.spotify_liked_status")
    result = await enrich(
        {
            "tracklist": TrackList(tracks=list(tracks), metadata={"operation": "test"}),
            "workflow_context": workflow,
        },
        {},
    )
    return result["tracklist"], uow


class TestLikedStatus:
    """A service says which songs the user likes there."""

    async def test_the_answers_mark_the_songs_for_the_next_node(self):
        liked, not_liked, unanswered = make_tracks(3)

        checked, _ = await _check_likes(
            liked, not_liked, unanswered, answers={liked.id: True, not_liked.id: False}
        )

        assert [t.is_liked_on("spotify") for t in checked.tracks] == [
            True,
            False,
            False,
        ]
        assert checked.tracks[2] is unanswered
        assert checked.metadata == {"operation": "test"}

    async def test_the_stored_likes_follow_the_answers(self):
        """A song without an answer keeps its like, and an old like keeps its date."""
        new, old, taken_back, unanswered = make_tracks(4)

        _, uow = await _check_likes(
            new,
            old,
            taken_back,
            unanswered,
            answers={new.id: True, old.id: True, taken_back.id: False},
            stored=(old.id, taken_back.id, unanswered.id),
        )

        likes = uow.get_like_repository()
        likes.save_track_likes_batch.assert_awaited_once_with(
            [(new.id, "spotify", None)], user_id=TEST_USER_ID
        )
        likes.delete_track_likes_batch.assert_awaited_once_with(
            [(taken_back.id, "spotify")], user_id=TEST_USER_ID
        )

    async def test_without_an_answer_nothing_is_stored(self):
        """Spotify is down, or no song has an id there."""
        song = make_track()

        checked, uow = await _check_likes(song, answers={}, stored=(song.id,))

        assert checked.tracks == [song]
        uow.commit.assert_not_awaited()


class TestPreferenceAndTagEnricherRegistration:
    """Verify enricher.preferences and enricher.tags are registered and that
    their config builders produce the right EnrichmentConfig. The full
    execution path is covered by test_enrich_tracks_use_case.py.
    """

    @pytest.mark.parametrize(
        "node_id",
        ["enricher.preferences", "enricher.tags", "enricher.artist_favorites"],
    )
    def test_static_enricher_node_registered(self, node_id: str):
        """The editor draws one tracklist input and one tracklist output port."""
        # Side-effect registration happens at import time; reference the module
        # so the import isn't flagged as unused.
        assert catalog.__name__.endswith("catalog")

        _, meta = get_node(node_id)
        assert meta["category"] == "enricher"
        assert meta["input_type"] == "tracklist"
        assert meta["output_type"] == "tracklist"

    @pytest.mark.parametrize(
        "enrichment_type", ["preferences", "tags", "artist_favorites"]
    )
    def test_builders_ignore_user_config(self, enrichment_type: str):
        """Builders select their enrichment type and ignore any user config."""
        config = static_enrichment_config(enrichment_type)(
            MagicMock(), {"metrics": ["total_plays"], "connector": "spotify"}
        )
        assert config == EnrichmentConfig(enrichment_type=enrichment_type)
