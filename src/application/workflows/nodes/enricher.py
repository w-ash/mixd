"""Enricher nodes that ask a service about the user, not about the songs.

Unlike the generic enricher pipeline (``factories.create_enricher_node``), which
stores numbers that a service gives, these nodes keep a yes or no in its own table.
"""

from collections.abc import Mapping

from src.application.connector_protocols import LikesChecker
from src.application.use_cases._shared.like_means import load_like_means
from src.application.use_cases._shared.new_likes import is_new_like, record_new_likes
from src.application.workflows.protocols import NodeResult
from src.config import get_logger
from src.domain.entities.connector import ConnectorDescriptor
from src.domain.entities.shared import JsonValue
from src.domain.entities.track import TrackList
from src.domain.repositories.uow import UnitOfWorkProtocol

from .execution_context import NodeContext
from .registry import NodeFn

logger = get_logger(__name__)


def make_liked_status_enricher(service: ConnectorDescriptor) -> NodeFn:
    """Build the node that asks one service which songs the user likes there.

    It marks the songs for the filters that follow, and corrects the stored likes. A
    like that mixd did not know rates its song, as in an import of likes. A song that
    the service gave no answer for keeps what mixd knew, and a like that is stored
    already keeps its date. One that mixd took back can still show here for a while,
    so only an import says that the user set it again.

    A like that the user took back there is deleted, so the song leaves the liked
    songs of that service. It stays on record at a service that mixd sends likes to:
    without it, the next export would like the song again.
    """
    gets_likes_from_mixd = "likes_export" in service.capabilities

    async def node_impl(
        context: dict[str, object],
        _config: Mapping[str, JsonValue],
    ) -> NodeResult:
        ctx = NodeContext(context)
        tracklist = ctx.extract_tracklist()
        checker = ctx.get_connector(service.name, LikesChecker)
        workflow_context = ctx.extract_workflow_context()

        await ctx.emit_phase_progress(
            "enrich", "enricher", f"Checking {service.display_name} saved status"
        )
        liked = await checker.check_likes(tracklist.tracks)

        async def _correct_stored_likes(uow: UnitOfWorkProtocol) -> None:
            like_repo = uow.get_like_repository()
            user_id = workflow_context.user_id
            records = await like_repo.get_records(
                list(liked), service.name, user_id=user_id
            )
            # The answer is a yes or no: it doesn't say since when.
            new = [
                song
                for song, yes in liked.items()
                if yes and is_new_like(records.get(song), None)
            ]
            means = await load_like_means(uow, user_id=user_id)
            await record_new_likes(
                dict.fromkeys(new),
                service,
                uow,
                user_id=user_id,
                means=means[service.name],
            )
            if not gets_likes_from_mixd:
                _ = await like_repo.delete_track_likes_batch(
                    [(song, service.name) for song in records if not liked[song]],
                    user_id=user_id,
                )
            await uow.commit()

        if liked:
            await workflow_context.execute_service(_correct_stored_likes)
        logger.info(
            "Liked status enrichment complete",
            service=service.name,
            liked=sum(liked.values()),
            unanswered=len(tracklist.tracks) - len(liked),
        )

        return {
            "tracklist": TrackList(
                tracks=[
                    track.with_connector_metadata(
                        service.name, {"is_liked": liked[track.id]}
                    )
                    if track.id in liked
                    else track
                    for track in tracklist.tracks
                ],
                metadata=tracklist.metadata,
            )
        }

    return node_impl
