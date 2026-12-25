"""Give stored songs the artist ids that their Spotify records lack.

A credit is linked to an artist by the service's artist id, never by a name.
An older import stored names only, so nothing that is stored can link them.
"""

from itertools import batched
from typing import Final

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_resolver import (
    resolve_track_payload_connector,
)
from src.config import get_logger
from src.domain.entities.playlist import SPOTIFY_CONNECTOR
from src.domain.matching.content_digest import DigestSide
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# Songs per read and per commit. Several requests, so that one that fails does
# not look like an outage.
_BATCH_SONGS: Final = 500


async def identify_credits(uow: UnitOfWorkProtocol, *, user_id: str) -> int:
    """Read the songs that only name their artists again, and count those that got ids.

    Commits each batch. A song that Spotify has no artist id for waits, longer
    each time. One that got no answer is asked about by the next import.
    """
    identifiers = await uow.get_connector_repository().list_unidentified_records(
        SPOTIFY_CONNECTOR, user_id=user_id
    )
    if not identifiers:
        return 0
    source = resolve_track_payload_connector(SPOTIFY_CONNECTOR, uow)
    resolution = TrackResolutionService()
    recorder = uow.get_resolution_recorder()
    count = 0
    for batch in batched(identifiers, _BATCH_SONGS, strict=False):
        # The read can take seconds, and must not hold a connection.
        await commit_batch(uow)
        answers = await source.get_track_payloads(batch)
        if answers.unanswered.issuperset(batch):
            logger.warning("Spotify gave no answer about songs without artist ids")
            break
        identified = {
            identifier: payload
            for identifier, payload in answers.found.items()
            if any(credit.connector_artist_identifier for credit in payload.artists)
        }
        ingested, _failed = await resolution.ingest_isolating(
            SPOTIFY_CONNECTOR, list(identified.values()), uow, user_id=user_id
        )
        count += len(ingested)
        _ = await recorder.clear_negatives(
            list(identified), user_id=user_id, connector_name=SPOTIFY_CONNECTOR
        )
        _ = await recorder.remember_no_match(
            [
                DigestSide(identifier)
                for identifier in batch
                if identifier not in identified and identifier not in answers.unanswered
            ],
            user_id=user_id,
            connector_name=SPOTIFY_CONNECTOR,
        )
        await commit_batch(uow)
    logger.info("Songs read again for artist ids", asked=len(identifiers), got=count)
    return count
