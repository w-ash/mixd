"""Link the credits of stored songs to artists.

A credit is linked by the service's artist id, never by a name. An older import
stored names only, so those songs are read from their service again first.
"""

from collections import defaultdict
from collections.abc import Sequence
from itertools import batched
from typing import Final

from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_catalog import descriptors_with
from src.application.use_cases._shared.connector_resolver import (
    resolve_track_payload_connector,
)
from src.config import create_matching_config, get_logger
from src.domain.entities import ConnectorTrack, Track
from src.domain.matching.artist_resolution import ArtistCreditSource
from src.domain.matching.config import MatchingConfig
from src.domain.matching.content_digest import DigestSide
from src.domain.repositories.minting import MintSummary
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# Songs per commit. For Spotify that is several requests, so that one that
# fails does not look like an outage.
_BATCH_SONGS: Final = 500


async def read_unidentified_records(uow: UnitOfWorkProtocol, *, user_id: str) -> None:
    """Store what each service says now about its songs without artist ids.

    A service that fails, or that the user is signed out of, costs only its own
    songs.
    """
    for service in descriptors_with("song_lookup"):
        try:
            await _read_songs_again(uow, service.name, user_id=user_id)
        except Exception:
            logger.warning(
                "Songs without artist ids not read",
                connector=service.name,
                exc_info=True,
            )
            await uow.rollback()


async def _read_songs_again(
    uow: UnitOfWorkProtocol, connector: str, *, user_id: str
) -> None:
    """Read one service's songs again, and commit each batch.

    A song that the service does not know, or knows without the ids, waits, longer
    each time. Only the first kind counts as a miss of its id. One that got no
    answer is asked about by the next import.
    """
    connectors = uow.get_connector_repository()
    identifiers = await connectors.list_unidentified_records(connector, user_id=user_id)
    if not identifiers:
        return
    source = resolve_track_payload_connector(connector, uow)
    recorder = uow.get_resolution_recorder()
    # A read can take seconds, and must not hold a connection.
    await commit_batch(uow)
    for batch in batched(identifiers, _BATCH_SONGS, strict=False):
        answers = await source.get_track_payloads(batch)
        found = {
            identifier: payload
            for identifier, payload in answers.found.items()
            if _identifies_its_artists(payload)
        }
        unidentified = (answers.found.keys() - found.keys()) | answers.unusable
        unknown = set(batch) - found.keys() - unidentified - answers.unanswered
        _ = await connectors.upsert_connector_tracks(connector, list(found.values()))
        _ = await recorder.clear_negatives(
            list(found), user_id=user_id, connector_name=connector
        )
        for waiting, absent in ((unknown, True), (unidentified, False)):
            _ = await recorder.remember_no_match(
                [DigestSide(identifier) for identifier in sorted(waiting)],
                user_id=user_id,
                connector_name=connector,
                absent=absent,
            )
        await commit_batch(uow)
        logger.info(
            "Songs read again for their artist ids",
            connector=connector,
            found=len(found),
            unknown=len(unknown),
            unidentified=len(unidentified),
            unanswered=len(answers.unanswered),
        )
        if answers.unanswered and not answers.found:
            logger.warning(
                "No answer about songs without artist ids", connector=connector
            )
            return


def _identifies_its_artists(payload: ConnectorTrack) -> bool:
    """Whether every credit of the payload has the service's artist id."""
    return bool(payload.artists) and all(
        credit.connector_artist_identifier is not None for credit in payload.artists
    )


async def link_stored_credits(uow: UnitOfWorkProtocol, *, user_id: str) -> None:
    """Link every credit whose stored record has the artist's id.

    A stored record serves every user, so another user's import can have
    brought the id. Commits each page.
    """
    connectors = uow.get_connector_repository()
    config = create_matching_config()
    after = None
    while sources := await connectors.list_unlinked_credit_sources(
        user_id=user_id, after_track_id=after, limit=_BATCH_SONGS
    ):
        after = sources[-1][0].id
        # An import links credits too, so the two take turns.
        await uow.get_track_repository().acquire_ingest_lock(user_id)
        _ = await mint_credit_page(uow, sources, user_id=user_id, config=config)
        await commit_batch(uow)


async def mint_credit_page(
    uow: UnitOfWorkProtocol,
    sources: Sequence[tuple[Track, ConnectorTrack]],
    *,
    user_id: str,
    config: MatchingConfig,
) -> MintSummary:
    """Hand one page's credits to the artist minter, one call per connector.

    The minter reads the connector-artist records a single service stored, so a
    page spanning services is one call each. ``canonicals`` is keyed by the
    payload's own identifier: two canonicals live-mapped to the same payload can
    only fill the first, which is the same arbitration the import path makes.

    Each call reads its tracks again: a track with payloads on two services had
    its credits linked by the first one's call.
    """
    by_connector: defaultdict[str, list[tuple[Track, ConnectorTrack]]] = defaultdict(
        list
    )
    for track, payload in sources:
        by_connector[payload.connector_name].append((track, payload))
    minter = uow.get_artist_minter()
    summaries: list[MintSummary] = []
    for connector, group in by_connector.items():
        current = await uow.get_track_repository().find_tracks_by_ids(
            [track.id for track, _ in group], with_credits=True
        )
        credits: list[ArtistCreditSource] = []
        canonicals: dict[str, Track] = {}
        for track, payload in group:
            key = payload.connector_track_identifier
            fresh = current.get(track.id)
            if fresh is None or key in canonicals:
                continue
            canonicals[key] = fresh
            credits.append(ArtistCreditSource(key, payload.artists))
        summaries.append(
            await minter.mint(
                connector, credits, canonicals, user_id=user_id, config=config
            )
        )
    return MintSummary(
        created=sum(s.created for s in summaries),
        reused=sum(s.reused for s in summaries),
        linked=sum(s.linked for s in summaries),
    )
