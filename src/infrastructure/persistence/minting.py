"""Minting as part of an import: which minters run, and what a failure costs.

Both import paths reach this through ``uow.mint_canonicals()``.
"""

from collections.abc import Mapping, Sequence

from src.config import get_logger
from src.domain.entities import Track
from src.domain.entities.resolution_event import EntityKind
from src.domain.matching.album_resolution import AlbumSource
from src.domain.matching.artist_resolution import ArtistCreditSource
from src.domain.matching.config import MatchingConfig
from src.domain.repositories.errors import is_transient_contention
from src.domain.repositories.minting import MinterProtocol
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.album_minting import AlbumNamer, album_minter

logger = get_logger(__name__)


async def mint_canonicals(
    uow: UnitOfWorkProtocol,
    connector: str,
    payloads: Sequence[AlbumSource],
    canonicals: Mapping[str, Track],
    *,
    user_id: str,
    config: MatchingConfig,
) -> int:
    """Mint artists, then albums, from the ids the payloads carry.

    Artists first: a new album's credits are linked to artists that exist. Last
    come the tracks whose payload only names an album. Returns the number of
    tracks put on an album.
    """
    _ = await _mint(
        uow,
        "artist",
        uow.get_artist_minter(),
        connector,
        [ArtistCreditSource(p.key, p.track_artists) for p in payloads],
        canonicals,
        user_id=user_id,
        config=config,
    )
    placed = 0
    for minter in (album_minter(uow), AlbumNamer(uow)):
        placed += await _mint(
            uow,
            "album",
            minter,
            connector,
            payloads,
            canonicals,
            user_id=user_id,
            config=config,
        )
    return placed


async def _mint[Source](
    uow: UnitOfWorkProtocol,
    kind: EntityKind,
    minter: MinterProtocol[Source],
    connector: str,
    sources: Sequence[Source],
    canonicals: Mapping[str, Track],
    *,
    user_id: str,
    config: MatchingConfig,
) -> int:
    """Run one minter, best effort, under its own savepoint. Returns the links it made.

    The tracks just resolved are the import. A minting failure must not cost
    them, so it is logged and the batch goes on. Transient contention still
    propagates: the caller's retry policy owns that. A batch with nothing to
    mint never opens the savepoint.
    """
    if not minter.needs_pass(connector, sources, canonicals):
        return 0
    try:
        async with uow.savepoint():
            summary = await minter.mint(
                connector, sources, canonicals, user_id=user_id, config=config
            )
    except Exception as error:
        if is_transient_contention(error):
            raise
        logger.error(
            f"{kind.title()} minting failed for {len(sources)} {connector} payloads",
            connector=connector,
            track_count=len(sources),
            exc_info=error,
        )
        return 0
    if not summary.empty:
        logger.info(
            f"{kind}s_minted",
            connector=connector,
            created=summary.created,
            reused=summary.reused,
            linked=summary.linked,
        )
    return summary.linked


__all__ = ["mint_canonicals"]
