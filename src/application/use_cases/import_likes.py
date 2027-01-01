"""Bring the songs that the user likes on a service into the library.

Works for any connector that declares ``likes_import``. Likes are only added: a
song that the user no longer likes there keeps its like here. A new like rates its song
(``_shared/new_likes.py``).
"""

from datetime import UTC, datetime, timedelta
import math
from typing import Final
from uuid import UUID

from attrs import Factory, define

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.after_import import complete_after_import
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_resolver import resolve_likes_reader
from src.application.use_cases._shared.like_means import load_like_means
from src.application.use_cases._shared.new_likes import (
    is_known_undated,
    is_new_like,
    record_new_likes,
)
from src.config import get_logger
from src.domain.entities import OperationResult
from src.domain.entities.likes import LikesPage
from src.domain.entities.operations import UNSET, checkpoint_time
from src.domain.entities.preference import LikeMeans
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

# The clock of a service and the one here can differ. A like that was set while an
# import ran must not count as older than that import.
_CLOCK_MARGIN: Final = timedelta(minutes=1)


@define(frozen=True, slots=True)
class ImportLikesCommand:
    """Whose likes to import, and from where."""

    user_id: str
    connector: str
    # Stop after the page that brings so many new likes. None: read on.
    max_imports: int | None = None
    # Read the whole list, also what an earlier import has read.
    force: bool = False


@define(slots=True)
class _Tally:
    """What an import has done so far."""

    imported: int = 0
    already_liked: int = 0
    failed: int = 0
    # Entries of the list that have no song.
    empty: int = 0


@define(slots=True)
class ImportLikesUseCase:
    """Reads a service's likes, page by page, and adds what is missing here.

    Where the service lists the newest like first, an import stops at the first page
    that ends with a like that is older than the last complete import. Songs that are
    liked here already are no reason to stop: they can be likes that mixd itself sent
    there, with the user's own behind them.

    An import is complete when it has stored every song on every page up to there. If
    a song fails, the limit ends it, the list gets shorter meanwhile, or it is shorter
    than the service says, the next import reads from the same place again. A like is
    stored once, so this costs only requests.
    """

    resolution: TrackResolutionService = Factory(TrackResolutionService)

    async def execute(
        self,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> OperationResult:
        """Import the likes. Each page is committed on its own.

        Raises:
            ValueError: If the connector has no likes to import.
        """
        emitter = progress_emitter or NullProgressEmitter()
        async with uow:
            service = uow.get_service_connector_provider().describe(command.connector)
            async with tracked_operation(
                emitter, f"Importing {service.display_name} Likes"
            ) as operation_id:
                newest_first = service.likes is not None and service.likes.newest_first
                tally = await self._read_all(
                    command,
                    uow,
                    emitter,
                    operation_id,
                    newest_first=newest_first,
                )
                await uow.commit()
                await complete_after_import(uow, user_id=command.user_id)
                return _summary(f"{service.display_name} Likes Import", tally)

    async def _read_all(
        self,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        operation_id: str,
        *,
        newest_first: bool,
    ) -> _Tally:
        """Read page after page. Only a complete import moves the mark."""
        reader = resolve_likes_reader(command.connector, uow)
        checkpoints = uow.get_checkpoint_repository()
        checkpoint = await checkpoints.get_or_create_sync_checkpoint(
            user_id=command.user_id, service=command.connector, entity_type="likes"
        )
        connection = await uow.get_connection_provider().connection(
            command.connector, command.user_id
        )
        began_at = datetime.now(UTC)
        last_complete = _last_complete(
            checkpoint.cursor, connection.account_id, began_at
        )
        read_until = None if command.force else last_complete

        means = (await load_like_means(uow, user_id=command.user_id))[command.connector]
        tally = _Tally()
        pages = seen = total = 0
        shrank = False
        cursor: str | None = None
        while True:
            pages += 1
            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=tally.imported + tally.already_liked,
                    total=total or None,
                    message=f"Fetching batch {pages}...",
                )
            )
            page = await reader.get_likes(cursor)
            await self._save_page(page, command, uow, tally, last_complete, means)
            await commit_batch(uow)

            seen += len(page.songs) + page.empty
            listed = total if page.total is None else page.total
            # A song moves up when one before it goes, maybe to a page that was read.
            shrank = shrank or listed < total
            total = listed
            cursor = page.cursor
            last_liked = page.songs[-1].liked_at if page.songs else None
            reached = (
                newest_first
                and read_until is not None
                and last_liked is not None
                and last_liked < read_until
            )
            is_enough = tally.imported >= (command.max_imports or math.inf)
            if cursor is None or reached or is_enough:
                break

        # A list without any song is no answer: it can't say that nothing is unread.
        read_the_list = cursor is None and seen >= max(total, 1)
        complete = (reached or read_the_list) and not (shrank or tally.failed)
        mark = f"{(began_at - _CLOCK_MARGIN).isoformat()}|{connection.account_id or ''}"
        _ = await checkpoints.save_sync_checkpoint(
            checkpoint.with_update(
                timestamp=datetime.now(UTC),
                cursor=mark if complete else UNSET,
                remote_total=total or UNSET,
            )
        )
        logger.info(
            "Likes import finished",
            connector=command.connector,
            pages=pages,
            imported=tally.imported,
            already_liked=tally.already_liked,
            failed=tally.failed,
            empty=tally.empty,
            complete=complete,
            listed=seen,
            remote_total=total,
        )
        return tally

    async def _save_page(
        self,
        page: LikesPage,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        tally: _Tally,
        last_complete: datetime | None,
        means: LikeMeans,
    ) -> None:
        """Store the likes of one page that are new here.

        On a service without dates, a like that was not there at the last complete
        import was set after it. One that mixd took back and that is still listed is
        noted again, because only an import after that can miss it.
        """
        service, user_id = command.connector, command.user_id
        likes = {like.song.connector_track_identifier: like for like in page.songs}
        found = await uow.get_connector_repository().find_tracks_by_connectors(
            [(service, identifier) for identifier in likes], user_id=user_id
        )
        tracks = {identifier: track for (_, identifier), track in found.items()}

        # The payload can name the album that the stored record does not.
        to_ingest = [
            like.song
            for identifier, like in likes.items()
            if identifier not in tracks or tracks[identifier].album_id is None
        ]
        if to_ingest:
            ingested, refused = await self.resolution.ingest_isolating(
                service, to_ingest, uow, user_id=user_id, describe="likes"
            )
            stored = [song for song in to_ingest if song not in refused]
            tracks |= {
                song.connector_track_identifier: track
                for song, track in zip(stored, ingested, strict=True)
            }
        tally.failed += page.unreadable + len(likes) - len(tracks)
        tally.empty += page.empty

        liked_at: dict[UUID, datetime | None] = {}
        for identifier, track in tracks.items():
            # Two records of one song: the latest like is what the user said last.
            dates = [
                d for d in (liked_at.get(track.id), likes[identifier].liked_at) if d
            ]
            liked_at[track.id] = max(dates, default=None)
        songs = list(liked_at)
        like_repo = uow.get_like_repository()
        records = await like_repo.get_records(songs, service, user_id=user_id)
        # A like that is here already keeps its date.
        new = {
            song: at
            for song, at in liked_at.items()
            if is_new_like(records.get(song), at, last_complete=last_complete)
        }
        still_listed = [
            (song, service)
            for song, record in records.items()
            if record.taken_back_at and liked_at[song] is None and song not in new
        ]
        await like_repo.mark_taken_back(still_listed, user_id=user_id)
        await record_new_likes(
            new,
            uow.get_service_connector_provider().describe(service),
            uow,
            user_id=user_id,
            means=means,
            set_after=last_complete,
            known_undated={s for s, r in records.items() if is_known_undated(r)},
        )
        tally.imported += len(new)
        tally.already_liked += len(liked_at) - len(new)


def _last_complete(
    cursor: str | None, account_id: str | None, now: datetime
) -> datetime | None:
    """When the last complete import began, if it read the likes of this account.

    None reads the whole list, so that is the answer to every doubt.
    """
    began_at, _, account = (cursor or "").partition("|")
    if account_id is None or account != account_id:
        return None
    try:
        return checkpoint_time(datetime.fromisoformat(began_at), now)
    except ValueError:
        # No import yet, or the offset of an earlier release.
        return None


def _summary(name: str, tally: _Tally) -> OperationResult:
    result = OperationResult(operation_name=name)
    metrics = result.summary_metrics
    imported, already_liked = tally.imported, tally.already_liked
    total = imported + already_liked
    metrics.add("imported", imported, "Likes Imported", significance=1)
    metrics.add("already_liked", already_liked, "Already Liked ✅", significance=2)
    metrics.add("candidates", total, "Candidates", significance=3)
    if total:
        metrics.add(
            "success_rate",
            imported / total * 100,
            "Success Rate",
            format="percent",
            significance=4,
        )
    if tally.failed:
        metrics.add("failed", tally.failed, "Could Not Import", significance=5)
        if not total:
            result.metadata["error"] = f"None of {tally.failed} likes could be stored"
    if tally.empty:
        metrics.add("empty", tally.empty, "Entries Without a Song", significance=6)
    return result


async def run_likes_import(
    user_id: str,
    *,
    connector: str,
    max_imports: int | None = None,
    force: bool = False,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Import the user's likes from a connector."""
    from src.application.runner import execute_use_case

    command = ImportLikesCommand(
        user_id=user_id, connector=connector, max_imports=max_imports, force=force
    )
    return await execute_use_case(
        lambda uow: ImportLikesUseCase().execute(command, uow, progress_emitter),
        user_id=user_id,
    )
