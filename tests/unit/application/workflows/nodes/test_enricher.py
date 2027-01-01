"""Tests for enricher workflow nodes.

Covers the liked status, and the registration and config builders of
enricher.preferences, enricher.tags and enricher.artist_favorites. Their execution
is covered at the use-case layer (test_enrich_tracks_use_case.py).
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

from attrs import evolve
import pytest

from src.application.connector_protocols import LikesChecker
from src.application.use_cases.enrich_tracks import EnrichmentConfig

# Importing the node catalog runs @node(...) decorators that register every
# workflow node type — required for get_node() to resolve the new entries.
from src.application.workflows.nodes import catalog
from src.application.workflows.nodes.enricher import make_liked_status_enricher
from src.application.workflows.nodes.factories import (
    static_enrichment_config,
)
from src.application.workflows.nodes.registry import get_node
from src.domain.entities.track import Track, TrackLike, TrackList
from src.infrastructure.connectors.discovery import describe_connector
from tests.fixtures import TEST_USER_ID, make_mock_uow, make_track, make_tracks


async def _check_likes(
    *tracks: Track,
    answers: dict[UUID, bool],
    stored: tuple[UUID, ...] = (),
    takes_likes: bool = False,
    taken_back_at: datetime | None = None,
) -> tuple[TrackList, MagicMock]:
    """Run the node of Spotify, which gives these answers. Gives the UoW too."""
    spotify = describe_connector("spotify")
    if not takes_likes:
        spotify = evolve(spotify, capabilities=spotify.capabilities - {"likes_export"})
    uow = make_mock_uow()
    uow.get_like_repository().get_records.return_value = {
        song: TrackLike(
            track_id=song,
            service="spotify",
            user_id=TEST_USER_ID,
            taken_back_at=taken_back_at,
        )
        for song in stored
        if song in answers
    }
    checker = AsyncMock(spec=LikesChecker)
    checker.check_likes.return_value = answers

    async def on_the_uow(work):
        await work(uow)

    workflow = MagicMock(user_id=TEST_USER_ID, execute_service=on_the_uow)
    workflow.connectors.describe.return_value = spotify
    workflow.connectors.get_connector.return_value = checker

    enrich = make_liked_status_enricher(spotify)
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
        # The song was liked there once, so its stored like marked it.
        not_liked = not_liked.with_connector_metadata("spotify", {"is_liked": True})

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

    @pytest.mark.parametrize("takes_likes", [False, True])
    async def test_only_what_changed_is_stored(self, takes_likes: bool):
        """An old like keeps its date, and a song without an answer keeps its like.

        One that was taken back goes, unless the next export could send it again.
        """
        new, old, taken_back, unanswered = make_tracks(4)
        before = datetime.now(UTC)

        _, uow = await _check_likes(
            new,
            old,
            taken_back,
            unanswered,
            answers={new.id: True, old.id: True, taken_back.id: False},
            stored=(old.id, taken_back.id, unanswered.id),
            takes_likes=takes_likes,
        )

        likes = uow.get_like_repository()
        [stored] = likes.save_track_likes_batch.await_args_list
        [(song, service, liked_at)] = stored.args[0]
        assert (song, service) == (new.id, "spotify")
        assert before <= liked_at <= datetime.now(UTC)
        gone = [
            like
            for call in likes.delete_track_likes_batch.await_args_list
            for like in call.args[0]
        ]
        assert gone == ([] if takes_likes else [(taken_back.id, "spotify")])

    async def test_a_like_that_mixd_just_took_back_is_no_new_one(self):
        """Spotify can still show it, and its answer has no date."""
        song = make_track()

        _, uow = await _check_likes(
            song,
            answers={song.id: True},
            stored=(song.id,),
            takes_likes=True,
            taken_back_at=datetime.now(UTC),
        )

        uow.get_like_repository().save_track_likes_batch.assert_not_awaited()
        uow.get_preference_repository().add_first_preferences.assert_not_awaited()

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
