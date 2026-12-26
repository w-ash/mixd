"""Apple Music's inward track resolver: catalog ids to library songs.

Catalog ids are asked about in chunks via ``GET /catalog/{sf}/songs?ids=`` (the
client owns chunking), which yields three outcomes:

1. ANSWERED: the shared planner decides, as for Spotify. It reuses the library's song
   that holds the ISRC, else the one with the same name, artist and length, else it
   creates a song. A suspect ISRC goes to review.
2. SUCCESSOR ID via ``playParams.catalogId``: Apple's own assertion that the
   requested id is stale. Dual mapping: primary on the successor id, secondary on
   the requested id (``DIRECT_IMPORT_STALE_ID``), plus a ``substituted`` event.
   Names don't decide here. Catalog and recent-played playParams are ``{id, kind}``
   only; ``catalogId`` arrives with library objects.
3. ABSENT from the response: the id goes on the no-match backoff clock.

An id in a chunk that failed is in none of them: Apple gave no answer, so it goes on no
clock. There is no artist/title search for an id that Apple cannot account for. Its
play stays in the ledger without a song, and a later import tries it again.

Planning and persistence run through the shared planned-write pipeline
(``WritePlanningResolver``). This module owns the ``playparams_catalog_id`` detection
label only.
"""

from typing import override

from src.config import get_logger
from src.config.telemetry import phase
from src.domain.entities import ConnectorTrack, Track
from src.domain.matching.evaluation_service import MatchEvaluationService
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors._shared.inward_track_resolver import (
    PlannedWrite,
    ProviderAnswer,
    ReuseMetadata,
    WritePlanningResolver,
)
from src.infrastructure.connectors._shared.successor_resolution import (
    SuccessorAssertion,
)
from src.infrastructure.connectors.apple.client import AppleMusicAPIClient
from src.infrastructure.connectors.apple.conversions import apple_connector_track
from src.infrastructure.connectors.apple.storefront import resolve_storefront

logger = get_logger(__name__)


class AppleMusicInwardResolver(WritePlanningResolver):
    """Resolves Apple Music catalog ids to library songs."""

    _client: AppleMusicAPIClient

    def __init__(
        self,
        client: AppleMusicAPIClient,
        match_evaluation_service: MatchEvaluationService | None = None,
    ):
        super().__init__(match_evaluation_service)
        self._client = client

    @property
    @override
    def connector_name(self) -> str:
        return "apple"

    @override
    def _normalize_id(self, raw_id: str) -> str:
        return str(raw_id).strip()

    @override
    def _extract_reuse_metadata(self, identifier: str) -> ReuseMetadata | None:
        """None: a catalog id says nothing before Apple is asked about it."""
        return None

    @override
    async def _create_tracks_batch(
        self,
        missing_ids: list[str],
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
    ) -> dict[str, Track]:
        """Fetch songs from the catalog in batch, mint tracks + mappings."""
        storefront = await resolve_storefront(self._client)
        if storefront is None:
            # Our problem (missing authorization / Apple unreachable), not the
            # ids' — no backoff is recorded, the next import retries in full.
            logger.warning(
                f"No Apple Music storefront available — "
                f"{len(missing_ids)} ids left unresolved"
            )
            return {}

        async with phase("api"):
            lookup = await self._client.get_songs_by_ids(storefront, missing_ids)
        # Ids in a failed chunk are UNANSWERED, not absent from the catalog —
        # same doctrine as the storefront arm above: our problem, not the
        # ids'. No backoff is recorded for them; the next import retries.
        unanswered_ids = set(lookup.failed_values)
        if unanswered_ids:
            logger.warning(
                f"{len(unanswered_ids)} Apple Music catalog ids unanswered "
                f"(chunk request failed) — no backoff, retried next import"
            )

        records: dict[str, ConnectorTrack] = {}
        for song in lookup.songs:
            records.setdefault(song.id, apple_connector_track(song))

        answers = [
            ProviderAnswer(
                requested_id=aid,
                record=record,
                # A successor is Apple's own assertion of identity, and a reuse by
                # name would not record it.
                names_decide=record.connector_track_identifier == aid,
            )
            for aid in missing_ids
            if (record := records.get(aid)) is not None
        ]
        writes = await self._plan_writes(answers, uow, user_id=user_id)
        result, failed_ids = await self._persist_planned_writes(
            writes, uow, user_id=user_id
        )
        if failed_ids:
            logger.warning(
                f"{len(failed_ids)} Apple Music ids answered but failed to "
                f"persist — retried next import"
            )

        absent = [
            aid
            for aid in missing_ids
            if aid not in records and aid not in unanswered_ids
        ]
        if absent:
            _ = await uow.get_resolution_recorder().remember_no_match(
                [self._no_match_side(aid, None) for aid in absent],
                user_id=user_id,
                connector_name=self.connector_name,
            )

        if result:
            _ = await uow.get_resolution_recorder().clear_negatives(
                list(result), user_id=user_id, connector_name=self.connector_name
            )

        return result

    @override
    def _successor_assertion(
        self, write: PlannedWrite, track: Track
    ) -> SuccessorAssertion | None:
        """Apple's successor assertion — creations only.

        A reuse maps the requested id directly onto its canonical and
        records no successor. The successor arrives as the playParams
        catalog id of the fetched song, hence ``"playparams_catalog_id"``;
        the shared seam owns the batching and the streak-reset rationale
        for keying each event to the *requested* id's connector track.
        """
        if not (write.creates_canonical and write.requested_id_is_stale):
            return None
        return SuccessorAssertion(
            requested_id=write.requested_id,
            returned_id=write.current_id,
            detection="playparams_catalog_id",
            track_id=track.id,
        )
