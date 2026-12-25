"""Mint canonical artists from the connector credits the library already stores.

An import mints artists from the ids its payload carries, so a track minted
before v0.12.1 — or backfilled into ``track_artists`` by migration 061, which
writes every credit with ``artist_id = NULL`` — has credits no canonical
artist owns. The last step of an import links those whose stored record has the
artist's id (``_shared/artist_credits.py``). A library nobody imports into
needs a run of its own.

This operation is that run, with a limit, a dry run and a report. It reads the stored payloads back —
never the network, and never MusicBrainz — and hands each page's credits to
the same ``uow.get_artist_minter()`` walk the import path uses, so every
identity decision is made in exactly one place. Artist *identity* against
MusicBrainz is the separate, slow half (``enrich_artists``); this one is only
as slow as the database.

Resumable by construction: a minted credit stops being NULL, so it leaves the
candidate query and a restart pages only what is left. A credit the minter
cannot fill — a Various Artists sentinel, a credited name no payload spelling
matches — stays a candidate and is re-read by every later run, which costs one
page read and writes nothing.
"""

from collections.abc import Sequence
from typing import Final
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.artist_credits import mint_credit_page
from src.application.use_cases._shared.artist_groups import regroup
from src.application.use_cases._shared.batch_commit import commit_batch
from src.config import create_matching_config, get_logger
from src.config.constants import BusinessLimits
from src.domain.entities import ConnectorTrack, Track
from src.domain.entities.operations import OperationResult
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.repositories.minting import MintSummary
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# Tracks per page and per commit. The page is one query and the minting walk a
# handful more, so the batch is wide — unlike enrichment, nothing here waits on
# a rate limit.
_PAGE_SIZE: Final = 500


@define(frozen=True, slots=True)
class MintArtistsCommand:
    """Selectors for one minting pass over the stored credits."""

    user_id: str
    limit: int | None = None
    dry_run: bool = False


@define(frozen=True, slots=True)
class MintArtistsResult:
    """Minting outcome.

    Every count rides in ``result.summary_metrics`` — every caller either
    renders that table or forwards the ``OperationResult`` whole.
    """

    result: OperationResult


@define(slots=True)
class _Tally:
    """Running counters for one pass."""

    tracks: int = 0
    created: int = 0
    reused: int = 0
    linked: int = 0
    # Dry run only: credits that name a service artist record, so the report
    # says what a real run would have to work with.
    available: int = 0

    def add(self, summary: MintSummary) -> None:
        self.created += summary.created
        self.reused += summary.reused
        self.linked += summary.linked


@define(slots=True)
class MintArtistsUseCase:
    """Walk the library's unminted credits through the import-path artist minter."""

    # Set only to make a test's library span several pages, never to tune a
    # real run: the page is also the commit window.
    page_size: int = _PAGE_SIZE

    async def execute(
        self,
        command: MintArtistsCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> MintArtistsResult:
        """Mint canonical artists for every credit the stored payloads can fill."""
        emitter = progress_emitter or NullProgressEmitter()
        config = create_matching_config()
        tally = _Tally()

        async with uow:
            connectors = uow.get_connector_repository()

            candidates = await connectors.count_unlinked_credit_sources(
                user_id=command.user_id
            )
            total = min(candidates, command.limit) if command.limit else candidates

            async with tracked_operation(
                emitter,
                "Minting artists from stored connector credits",
                # None, not 0: a fully minted library is the steady state, and a
                # zero total is rejected as a malformed operation.
                total_items=total or None,
            ) as operation_id:
                after: UUID | None = None
                while (page_size := self._next_page_size(command, tally)) > 0:
                    sources = await connectors.list_unlinked_credit_sources(
                        user_id=command.user_id,
                        after_track_id=after,
                        limit=page_size,
                    )
                    if not sources:
                        break
                    # Ordered by ``tracks.id``, so the last pair's track is the
                    # page's high-water mark and the next page starts past it.
                    after = sources[-1][0].id
                    tally.tracks += len({track.id for track, _ in sources})

                    if command.dry_run:
                        tally.available += _identified_credits(sources)
                    else:
                        tally.add(
                            await mint_credit_page(
                                uow, sources, user_id=command.user_id, config=config
                            )
                        )
                        await commit_batch(uow)

                    await emitter.emit_progress(
                        create_progress_event(
                            operation_id,
                            current=tally.tracks,
                            total=total or None,
                            message=f"Minted artists for {tally.tracks} track(s)",
                        )
                    )
                if tally.linked:
                    await regroup(uow, user_id=command.user_id)
                    await commit_batch(uow)

        logger.info(
            "Artist minting complete",
            user_id=command.user_id,
            dry_run=command.dry_run,
            tracks=tally.tracks,
            created=tally.created,
            reused=tally.reused,
            linked=tally.linked,
        )
        return self._build_result(tally, dry_run=command.dry_run)

    def _next_page_size(self, command: MintArtistsCommand, tally: _Tally) -> int:
        """How many tracks the next page may take — 0 once ``limit`` is spent."""
        if command.limit is None:
            return self.page_size
        return max(0, min(self.page_size, command.limit - tally.tracks))

    def _build_result(self, tally: _Tally, *, dry_run: bool) -> MintArtistsResult:
        """Render the run's counters as a reportable result."""
        operation_name = "Artist Minting (dry run)" if dry_run else "Artist Minting"
        result = OperationResult(operation_name=operation_name, execution_time=0.0)
        result.metadata["dry_run"] = dry_run
        result.summary_metrics.add(
            "tracks_processed", tally.tracks, "Tracks Processed", significance=0
        )
        result.summary_metrics.add(
            "artists_created", tally.created, "Artists Created", significance=1
        )
        result.summary_metrics.add(
            "artists_reused", tally.reused, "Artists Reused", significance=2
        )
        result.summary_metrics.add(
            "credits_linked", tally.linked, "Credits Linked", significance=3
        )
        if dry_run:
            result.summary_metrics.add(
                "credits_available",
                tally.available,
                "Credits With Service Ids",
                significance=4,
            )
        return MintArtistsResult(result=result)


def _identified_credits(sources: Sequence[tuple[Track, ConnectorTrack]]) -> int:
    """Credits across a page that name a service artist record."""
    return sum(
        1
        for _, payload in sources
        for credit in payload.artists
        if credit.connector_artist_identifier is not None
    )


async def run_mint_artists(
    *,
    user_id: str,
    limit: int | None = None,
    dry_run: bool = False,
    progress_emitter: ProgressEmitter | None = None,
) -> MintArtistsResult:
    """Mint via ``execute_use_case``, for CLI, API and chat."""
    from src.application.runner import execute_use_case

    command = MintArtistsCommand(user_id=user_id, limit=limit, dry_run=dry_run)
    return await execute_use_case(
        lambda uow: MintArtistsUseCase().execute(
            command, uow, progress_emitter=progress_emitter
        ),
        user_id=user_id,
        statement_timeout=BusinessLimits.BULK_IMPORT_STATEMENT_TIMEOUT,
    )


__all__ = [
    "MintArtistsCommand",
    "MintArtistsResult",
    "MintArtistsUseCase",
    "run_mint_artists",
]
