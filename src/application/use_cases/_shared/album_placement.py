"""Put stored tracks on albums, through the code that an import runs.

An import skips a track that the library already has, and it can map one to a
record that names no album. So a track can be on no album although one of its
service records names one. These functions hand the stored payloads to
``uow.mint_canonicals()``, which decides as it does for a new payload. What is
left can only name an album, and goes on the one album that has the name.
"""

from collections.abc import Awaitable, Callable, Iterator, Sequence
from functools import partial
from typing import Final
from uuid import UUID

from src.application.use_cases._shared.batch_commit import commit_batch
from src.config import create_matching_config, get_logger
from src.domain.entities.album import album_placement
from src.domain.entities.track import Track
from src.domain.entities.track_mapping import TrackMapping
from src.domain.matching.album_resolution import AlbumSource, NamedTracks
from src.domain.repositories.album_placement import UnplacedTrack
from src.domain.repositories.errors import is_transient_contention
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# Tracks per commit, for a whole library.
_BATCH_TRACKS: Final = 500


async def place_after_import(uow: UnitOfWorkProtocol, *, user_id: str) -> None:
    """Leave no track of the user off an album that one of its services names.

    The last step of an import, which has committed its own work. A failure here
    is logged and does not change the import's result: the next import tries
    again.
    """
    try:
        _ = await place_library_tracks(uow, user_id=user_id)
        _ = await place_library_tracks_by_name(uow, user_id=user_id)
    except Exception:
        logger.exception("Tracks not placed on albums after an import")
        await uow.rollback()


async def place_library_tracks(uow: UnitOfWorkProtocol, *, user_id: str) -> int:
    """Place every track of the user that is on no album, and count them.

    Only those that a service puts on one of its albums. Commits each batch. A
    batch that waits too long for an import is left for the next run.
    """
    placement = uow.get_album_placement_repository()
    run = partial(_commit_unless_contended, uow, user_id=user_id)
    _ = await run(partial(placement.link_stored_albums, user_id=user_id))
    placed = 0
    for batch in _whole_albums(await placement.list_unplaced_tracks(user_id=user_id)):
        placed += await run(partial(_mint, uow, batch, user_id=user_id))
    return placed


async def place_library_tracks_by_name(uow: UnitOfWorkProtocol, *, user_id: str) -> int:
    """Place the user's tracks that only name an album, and count them.

    A name leads only to an album that a service calls one, so this comes after
    the import or the run that can have learned of one. Commits each batch, as
    :func:`place_library_tracks` does.
    """
    run = partial(_commit_unless_contended, uow, user_id=user_id)
    placed = 0
    named = await uow.get_album_placement_repository().list_named_only_tracks(
        user_id=user_id
    )
    for start in range(0, len(named), _BATCH_TRACKS):
        batch = named[start : start + _BATCH_TRACKS]
        placed += await run(partial(_place_named, uow, batch, user_id=user_id))
    return placed


async def replace_tracks(
    uow: UnitOfWorkProtocol,
    *,
    to_track: UUID | None,
    mapping: TrackMapping,
    user_id: str,
) -> None:
    """Decide the albums of two tracks again after a mapping left one of them.

    ``mapping`` is as it was before. The track that had it leaves
    the album that the record put it on or named, unless another of its services
    does so too. Then each of them that is on no album is placed. Runs in the
    caller's transaction, which holds the ingest lock.
    """
    placement = uow.get_album_placement_repository()
    await placement.release_track(
        mapping.track_id,
        left_by=mapping.connector_track_id,
        mapped_at=mapping.created_at,
        user_id=user_id,
    )
    track_ids = [mapping.track_id, *([to_track] if to_track else ())]
    _ = await placement.link_stored_albums(user_id=user_id, track_ids=track_ids)
    unplaced = await placement.list_unplaced_tracks(
        user_id=user_id, track_ids=track_ids
    )
    if unplaced:
        _ = await _mint(uow, unplaced, user_id=user_id)
    named = await placement.list_named_only_tracks(user_id=user_id, track_ids=track_ids)
    if named:
        _ = await _place_named(uow, named, user_id=user_id)


async def _commit_unless_contended(
    uow: UnitOfWorkProtocol, write: Callable[[], Awaitable[int]], *, user_id: str
) -> int:
    """One write and its commit; 0 when another transaction held it up too long.

    An import writes a track before it asks for an album, and this the other
    way round. So the two take turns, under the import's own lock.
    """
    written = 0
    try:
        async with uow.savepoint():
            await uow.get_track_repository().acquire_ingest_lock(user_id)
            written = await write()
    except Exception as error:
        if not is_transient_contention(error):
            raise
        logger.warning("Tracks not placed on albums: database busy", exc_info=True)
    await commit_batch(uow)
    return written


def _whole_albums(unplaced: Sequence[UnplacedTrack]) -> Iterator[list[UnplacedTrack]]:
    """Batches that never split a service album: its tracks decide its credit."""
    batch: list[UnplacedTrack] = []
    for track in unplaced:
        # In order of the service album, so a new one starts at a new id.
        starts_album = not batch or batch[-1].connector_album_id != (
            track.connector_album_id
        )
        if starts_album and len(batch) >= _BATCH_TRACKS:
            yield batch
            batch = []
        batch.append(track)
    if batch:
        yield batch


async def _mint(
    uow: UnitOfWorkProtocol, unplaced: Sequence[UnplacedTrack], *, user_id: str
) -> int:
    """Give one batch's stored payloads to the import's minting step."""
    pairs = await uow.get_album_placement_repository().load_payloads(
        [track.connector_track_id for track in unplaced], user_id=user_id
    )
    sources: dict[str, list[AlbumSource]] = {}
    canonicals: dict[str, dict[str, Track]] = {}
    for track, payload in pairs:
        key = payload.connector_track_identifier
        sources.setdefault(payload.connector_name, []).append(
            AlbumSource(key, album_placement(payload), payload.artists)
        )
        canonicals.setdefault(payload.connector_name, {})[key] = track
    placed = 0
    for connector in sorted(sources):
        placed += await uow.mint_canonicals(
            connector,
            sources[connector],
            canonicals[connector],
            user_id=user_id,
            config=create_matching_config(),
        )
    return placed


async def _place_named(
    uow: UnitOfWorkProtocol, named: Sequence[NamedTracks], *, user_id: str
) -> int:
    """Put one batch on the albums that it names."""
    return await uow.get_album_placement_repository().place_by_name(
        named, user_id=user_id
    )
