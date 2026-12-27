"""Connector playlist cache management.

Four entry points, one private primitive. Split follows Command-Query
Separation (CQS) so each caller's intent is unambiguous:

- ``sync_connector_playlist`` — per-playlist fetch + upsert for single-item callers
- ``get_current_connector_playlists`` — **Query**: read-through, returns the
  current ``ConnectorPlaylist`` for each id (cache-first, fetch on miss).
  The caller cannot observe cache hits vs network fetches; that's an
  implementation detail.
- ``ensure_connector_playlist_cache`` — **Command**: mutates the cache when
  entries are stale, returns metrics only (no playlist data). For callers
  who want "warm the cache" intent without wanting the data back.
- ``forget_playlist_access`` — withdraws a user's access when the account changes

Each takes the ``user_id`` of the account that fetches. A playlist the user has
not seen is a cache miss, so the service decides whether they may have it.

The first three never commit — callers own the transaction boundary so they can
compose additional writes (canonical Playlist, PlaylistLink, tag
application) inside the same UoW. The one exception is a refusal: the user's
access is withdrawn and committed at once, because the error rolls back the
caller's work. So fetch before you write.
"""

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from operator import itemgetter

from attrs import define

from src.application.connector_protocols import PlaylistFetchProgress
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_reader,
)
from src.config import get_logger
from src.config.constants import PlaylistConstants
from src.config.settings import settings
from src.domain.entities.playlist import ConnectorPlaylist
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import (
    PlaylistAccessRefusedError,
    PlaylistTracksUnavailableError,
    SongsNotShownYetError,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

OnPageFactory = Callable[[str], PlaylistFetchProgress | None]
"""Factory mapping a connector_playlist_identifier to its per-page callback.

Returning ``None`` opts that specific playlist out of progress emission,
e.g. for cache-only reads where pagination doesn't happen. The callback
type itself lives on ``PlaylistReader`` in connector_protocols."""


@define(frozen=True, slots=True)
class RefreshFailure:
    """One connector playlist that failed during fetch or upsert."""

    connector_playlist_identifier: ConnectorPlaylistIdentifier
    error: Exception

    @property
    def message(self) -> str:
        """The reason, for a person to read."""
        return str(self.error)


@define(frozen=True, slots=True)
class EnsureCacheOutcome:
    """Result of ``ensure_connector_playlist_cache``.

    Metrics only — by design. Callers that want the playlist data must
    use ``get_current_connector_playlists`` instead.
    """

    fetched: Sequence[str] = ()
    cache_hit: Sequence[str] = ()
    failed: Sequence[RefreshFailure] = ()


def has_fresh_cache(
    cached_by_id: dict[str, ConnectorPlaylist], connector_id: str
) -> bool:
    """True when the playlist's tracks are cached and the snapshot dates them."""
    cached = cached_by_id.get(connector_id)
    return cached is not None and cached.tracks_known and cached.snapshot_id is not None


async def forget_playlist_access(connector_name: str, *, user_id: str) -> None:
    """Withdraw the user's access to every cached playlist of a connector.

    For a connect or a disconnect: the next account can be a different one.
    """
    from src.application.runner import execute_use_case

    async def _forget(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            await uow.get_connector_playlist_repository().forget(
                connector_name, user_id=user_id
            )
            await uow.commit()

    await execute_use_case(_forget, user_id=user_id)


async def _withdraw_access(
    connector_name: str,
    identifiers: Sequence[str],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> None:
    """Record, at once, that the service refused the user these playlists."""
    await uow.get_connector_playlist_repository().forget(
        connector_name, identifiers, user_id=user_id
    )
    await commit_batch(uow)


async def fetch_connector_playlist(
    connector_name: str,
    connector_playlist_identifier: ConnectorPlaylistIdentifier,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> ConnectorPlaylist:
    """Read one playlist from its service, and store nothing of it.

    Raises:
        ValueError: If the connector returns no playlist.
        PlaylistAccessRefusedError: If the service refuses it to the user. That is
            recorded.
    """
    connector_instance = resolve_playlist_reader(connector_name, uow)
    try:
        connector_playlist = await connector_instance.get_playlist(
            connector_playlist_identifier
        )
    except PlaylistAccessRefusedError:
        await _withdraw_access(
            connector_name, [connector_playlist_identifier], uow, user_id=user_id
        )
        raise

    if not connector_playlist:
        raise ValueError(
            f"Playlist not found on {connector_name}: {connector_playlist_identifier}"
        )
    return connector_playlist


async def sync_connector_playlist(
    connector_name: str,
    connector_playlist_identifier: ConnectorPlaylistIdentifier,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> ConnectorPlaylist:
    """Fetch one external playlist and upsert it into ``DBConnectorPlaylist``.

    All users share that row, and it is locked until the caller commits.

    Raises:
        ValueError: If the connector returns no playlist.
        PlaylistTracksUnavailableError: If the service withholds the tracks: a sync
            would read that as an empty playlist.
    """
    connector_playlist = await fetch_connector_playlist(
        connector_name, connector_playlist_identifier, uow, user_id=user_id
    )
    if not connector_playlist.tracks_known:
        raise PlaylistTracksUnavailableError(connector_name, connector_playlist.name)

    cp_repo = uow.get_connector_playlist_repository()
    stored_playlist = await cp_repo.upsert_model(connector_playlist, user_id=user_id)

    logger.info(
        "Synced connector playlist to database",
        connector=connector_name,
        connector_playlist_identifier=connector_playlist_identifier,
        db_id=stored_playlist.id,
        track_count=len(stored_playlist.items),
    )

    return stored_playlist


async def refuse_what_shows_late(
    found: ConnectorPlaylist, uow: UnitOfWorkProtocol, *, user_id: str
) -> None:
    """Stop a read from shortening mixd's copy just after mixd wrote the playlist.

    Raises:
        SongsNotShownYetError: If the service shows fewer entries than were there
            after a write that is not long ago.
    """
    service, identifier = found.connector_name, found.connector_playlist_identifier
    sent = await uow.get_connector_playlist_repository().entries_written(
        service,
        identifier,
        since=datetime.now(UTC) - PlaylistConstants.SONGS_SHOW_WITHIN,
        user_id=user_id,
    )
    if sent is not None and found.entry_count < sent:
        label = uow.get_service_connector_provider().describe(service).display_name
        raise SongsNotShownYetError(
            label, found.name, shown=found.entry_count, sent=sent
        )


async def get_current_connector_playlists(
    connector_name: str,
    connector_playlist_identifiers: Sequence[ConnectorPlaylistIdentifier],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    cached_by_id: dict[str, ConnectorPlaylist] | None = None,
    on_page_factory: OnPageFactory | None = None,
    force: bool = False,
) -> tuple[dict[str, ConnectorPlaylist], list[RefreshFailure]]:
    """Return the current ConnectorPlaylist for each requested id.

    Read-through semantics: if the cache has a fresh snapshot we use it,
    otherwise we fetch from the connector and upsert into the cache. From
    the caller's perspective this is a pure read — every id either lands
    in the returned dict (success) or in the failures list. No "skipped"
    dimension exists because the caller can't act on one; they need data.

    Pass a pre-loaded ``cached_by_id`` when the caller already has it
    (saves a redundant cache lookup). Pass ``on_page_factory``
    to emit per-page progress during network fetches — cache hits never
    invoke it.

    When ``force`` is True every id is fetched fresh regardless of cache
    state — used by the user-driven "Re-fetch" / ``--refresh`` paths so
    a known-stale cache can be repopulated without manual intervention.

    Does NOT commit — caller owns the transaction boundary.
    """
    by_id, to_fetch = await _split_cached(
        connector_name,
        connector_playlist_identifiers,
        uow,
        user_id=user_id,
        cached_by_id=cached_by_id,
        force=force,
    )

    fetched_by_id, failures = await _fetch_and_upsert_batch(
        connector_name,
        to_fetch,
        uow,
        user_id=user_id,
        on_page_factory=on_page_factory,
    )
    by_id.update(fetched_by_id)

    return by_id, failures


async def ensure_connector_playlist_cache(
    connector_name: str,
    connector_playlist_identifiers: Sequence[ConnectorPlaylistIdentifier],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    force: bool = False,
) -> EnsureCacheOutcome:
    """Ensure each id has a fresh-cached ConnectorPlaylist; return metrics.

    Command-side of the CQS split: mutates the cache when entries are
    stale and reports counts (``fetched`` / ``cache_hit`` / ``failed``).
    Does NOT return the playlists themselves — callers who need the data
    should call ``get_current_connector_playlists`` instead. Forcing that
    split makes it impossible to accidentally discard cache-hit data at
    the API boundary (the bug class this function used to have).

    When ``force`` is True every id is fetched fresh regardless of cache
    state — backs the user-driven ``--refresh`` / "Re-fetch" affordances.

    Does NOT commit — caller owns the transaction boundary.
    """
    cached, to_fetch = await _split_cached(
        connector_name,
        connector_playlist_identifiers,
        uow,
        user_id=user_id,
        force=force,
    )

    fetched_by_id, failures = await _fetch_and_upsert_batch(
        connector_name, to_fetch, uow, user_id=user_id
    )

    return EnsureCacheOutcome(
        fetched=list(fetched_by_id.keys()),
        cache_hit=list(cached),
        failed=failures,
    )


async def _split_cached(
    connector_name: str,
    identifiers: Sequence[ConnectorPlaylistIdentifier],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    cached_by_id: dict[str, ConnectorPlaylist] | None = None,
    force: bool,
) -> tuple[dict[str, ConnectorPlaylist], list[ConnectorPlaylistIdentifier]]:
    """Split the identifiers into usable cache entries and those to fetch.

    Loads only the requested playlists, because each carries all its tracks.
    """
    unique_ids = list(dict.fromkeys(identifiers))
    if cached_by_id is None:
        cp_repo = uow.get_connector_playlist_repository()
        cached_by_id = {
            cp.connector_playlist_identifier: cp
            for cp in await cp_repo.find_by_identifiers(
                connector_name, unique_ids, user_id=user_id
            )
        }

    hits: dict[str, ConnectorPlaylist] = {}
    to_fetch: list[ConnectorPlaylistIdentifier] = []
    for cid in unique_ids:
        if not force and has_fresh_cache(cached_by_id, cid):
            hits[cid] = cached_by_id[cid]
        else:
            to_fetch.append(cid)
    return hits, to_fetch


async def _fetch_and_upsert_batch(
    connector_name: str,
    ids_to_fetch: Sequence[ConnectorPlaylistIdentifier],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    on_page_factory: OnPageFactory | None = None,
) -> tuple[dict[str, ConnectorPlaylist], list[RefreshFailure]]:
    """Bounded-concurrent fetch + sequential DB upsert.

    TaskGroup gives us structured cancellation; Semaphore bounds the
    concurrency against the connector's rate limits. DB upserts run
    sequentially because SQLAlchemy async sessions aren't
    concurrency-safe. ``on_page_factory`` is invoked lazily per id to
    build a per-playlist pagination callback (returns ``None`` if the
    caller doesn't want progress for that id).
    """
    if not ids_to_fetch:
        return {}, []

    connector = resolve_playlist_reader(connector_name, uow)
    semaphore = asyncio.Semaphore(
        settings.api.for_connector(connector_name).concurrency
    )

    async def _fetch_one(
        cid: ConnectorPlaylistIdentifier,
    ) -> ConnectorPlaylist | Exception:
        async with semaphore:
            try:
                on_page = on_page_factory(cid) if on_page_factory else None
                cp = await connector.get_playlist(cid, on_page=on_page)
            except Exception as exc:
                logger.warning(
                    "Failed to fetch connector playlist",
                    connector=connector_name,
                    connector_playlist_identifier=cid,
                    exc_info=True,
                )
                return exc
            else:
                return cp or ValueError("the service returned no playlist")

    async with asyncio.TaskGroup() as tg:
        tasks = [(cid, tg.create_task(_fetch_one(cid))) for cid in ids_to_fetch]

    fetched: list[tuple[ConnectorPlaylistIdentifier, ConnectorPlaylist]] = []
    failed: list[RefreshFailure] = []
    for cid, task in tasks:
        outcome = task.result()
        if isinstance(outcome, Exception):
            failed.append(
                RefreshFailure(connector_playlist_identifier=cid, error=outcome)
            )
        else:
            fetched.append((cid, outcome))

    refused = [
        f.connector_playlist_identifier
        for f in failed
        if isinstance(f.error, PlaylistAccessRefusedError)
    ]
    if refused:
        await _withdraw_access(connector_name, refused, uow, user_id=user_id)

    cp_repo = uow.get_connector_playlist_repository()
    stored: dict[str, ConnectorPlaylist] = {}
    # The same row order as in a listing, so that the two cannot deadlock.
    for cid, cp in sorted(fetched, key=itemgetter(0)):
        stored[cid] = await cp_repo.upsert_model(cp, user_id=user_id)
        if not cp.tracks_known:
            error = PlaylistTracksUnavailableError(connector_name, cp.name)
            failed.append(
                RefreshFailure(connector_playlist_identifier=cid, error=error)
            )

    return {cid: stored[cid] for cid, cp in fetched if cp.tracks_known}, failed
