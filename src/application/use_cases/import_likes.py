"""Bring the songs that the user likes on a service into the library.

Works for any connector that declares ``likes_import``. Likes are only added: a
song that the user no longer likes there keeps its like here.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from attrs import Factory, define, field

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.after_import import complete_after_import
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_resolver import resolve_likes_reader
from src.config import get_logger
from src.domain.entities import OperationResult
from src.domain.entities.likes import LikedSong, LikesPage
from src.domain.entities.operations import UNSET
from src.domain.entities.progress import (
    NullProgressEmitter,
    ProgressEmitter,
    create_progress_event,
    tracked_operation,
)
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.domain.services.sync_progress import LikesMark, failures_in_a_row

logger = get_logger(__name__)

# The clock of a service and the one here can differ. A like that was set while an
# import ran must not count as older than that import.
_CLOCK_MARGIN: Final = timedelta(minutes=1)

# When so many songs can't be stored one after the other, the songs are not at fault.
_GIVE_UP_AFTER: Final = 100


@define(frozen=True, slots=True)
class ImportLikesCommand:
    """Whose likes to import, and from where."""

    user_id: str
    connector: str
    # The most songs to like. None: all.
    max_imports: int | None = None
    # Read the whole list, also what an earlier import has read.
    force: bool = False


@define(slots=True)
class _Tally:
    """What an import has done so far."""

    imported: int = 0
    already_liked: int = 0
    # When each song was liked that could not be stored. None: the service doesn't say.
    failed: list[datetime | None] = field(factory=list)
    failed_in_a_row: int = 0

    @property
    def gave_up(self) -> bool:
        return self.failed_in_a_row >= _GIVE_UP_AFTER


@define(slots=True)
class ImportLikesUseCase:
    """Reads a service's likes, page by page, and adds what is missing here.

    Where the service lists the newest like first, an import stops at the first page
    that ends with a like that is older than the last complete import. Songs that are
    liked here already are no reason to stop: they can be likes that mixd itself sent
    there, with the user's own behind them.

    An import is complete when it has tried every song on every page up to there. The
    limit, a list that is shorter than the service says, and an import that gave up
    leave it incomplete, and the next one starts from the same place. A song that
    can't be stored doesn't (``LikesMark``).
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
        now = datetime.now(UTC)
        # A forced import starts over, so that a song which fails gets two tries again.
        mark = LikesMark.parse(
            None if command.force else checkpoint.cursor,
            account=connection.account_name or "",
            now=now,
        )

        tally = _Tally()
        seen = most = pages = 0
        remote_total: int | None = None
        cursor: str | None = None
        asked: set[str] = set()
        while True:
            pages += 1
            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=tally.imported + tally.already_liked,
                    total=remote_total,
                    message=f"Fetching batch {pages}...",
                )
            )
            page = await reader.get_likes(cursor)
            remote_total = remote_total if page.total is None else page.total
            seen += len(page.songs) + len(page.unreadable)
            most = max(most, page.total or 0)

            tried_all = await self._save_page(page, command, uow, tally)
            dates = [like.liked_at for like in page.songs] or page.unreadable
            reached = newest_first and mark.is_reached_by(dates)
            # No song at all is no answer: it can't say that nothing is unread.
            read_the_list = page.cursor is None and seen >= max(most, 1)
            complete = tried_all and not tally.gave_up and (reached or read_the_list)
            checkpoint = await checkpoints.save_sync_checkpoint(
                checkpoint.with_update(
                    timestamp=datetime.now(UTC),
                    cursor=mark.after(now - _CLOCK_MARGIN, tally.failed).cursor
                    if complete
                    else UNSET,
                    remote_total=UNSET if remote_total is None else remote_total,
                )
            )
            await commit_batch(uow)
            if reached or page.cursor is None or not tried_all:
                break
            if tally.imported == command.max_imports or tally.gave_up:
                break
            cursor = page.cursor
            if cursor in asked:
                raise RuntimeError("The service gives the same page of likes again")
            asked.add(cursor)

        logger.info(
            "Likes import finished",
            connector=command.connector,
            pages=pages,
            imported=tally.imported,
            already_liked=tally.already_liked,
            failed=len(tally.failed),
            complete=complete,
            listed=seen,
            remote_total=remote_total,
        )
        return tally

    async def _save_page(
        self,
        page: LikesPage,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        tally: _Tally,
    ) -> bool:
        """Like the songs of one page here. Gives whether every one was tried.

        Only a song that is liked here afterwards takes a place in the limit, so the
        ones that fail can't hide those behind them.
        """
        service, user_id = command.connector, command.user_id
        likes = {like.song.connector_track_identifier: like for like in page.songs}
        tally.failed += page.unreadable

        found = await uow.get_connector_repository().find_tracks_by_connectors(
            [(service, identifier) for identifier in likes], user_id=user_id
        )
        known = {identifier: track for (_, identifier), track in found.items()}
        places = [service, "mixd"]
        liked_on = await uow.get_like_repository().get_liked_status_batch(
            [track.id for track in known.values()], places, user_id=user_id
        )
        missing = [
            identifier
            for identifier in likes
            if identifier not in known
            or len(liked_on.get(known[identifier].id, ())) < len(places)
        ]
        tally.already_liked += len(likes) - len(missing)

        # The payload can name the album that the stored record does not.
        if on_no_album := [
            likes[identifier].song
            for identifier, track in known.items()
            if track.album_id is None
        ]:
            _ = await self.resolution.ingest_isolating(
                service, on_no_album, uow, user_id=user_id, describe="likes"
            )

        ids = {identifier: track.id for identifier, track in known.items()}
        while missing:
            room = (
                len(missing)
                if command.max_imports is None
                else command.max_imports - tally.imported
            )
            if room <= 0 or tally.gave_up:
                return False
            taken, missing = missing[:room], missing[room:]
            await self._like(
                [likes[identifier] for identifier in taken],
                command,
                uow,
                tally,
                ids=ids,
                liked_on=liked_on,
            )
        return True

    async def _like(
        self,
        likes: Sequence[LikedSong],
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        tally: _Tally,
        *,
        ids: Mapping[str, UUID],
        liked_on: Mapping[UUID, set[str]],
    ) -> None:
        """Like these songs here. ``ids`` has those that the library knows."""
        service, user_id = command.connector, command.user_id
        like_repo = uow.get_like_repository()
        places = [service, "mixd"]

        tracks = dict(ids)
        liked = dict(liked_on)
        new = [
            like.song
            for like in likes
            if like.song.connector_track_identifier not in ids
        ]
        if new:
            ingested, refused = await self.resolution.ingest_isolating(
                service, new, uow, user_id=user_id, describe="likes"
            )
            failed = {song.connector_track_identifier for song in refused}
            stored = [
                song.connector_track_identifier
                for song in new
                if song.connector_track_identifier not in failed
            ]
            tracks |= {
                identifier: track.id
                for identifier, track in zip(stored, ingested, strict=True)
            }
            # A new record can turn out to be a song that is liked already.
            liked |= await like_repo.get_liked_status_batch(
                [track.id for track in ingested], places, user_id=user_id
            )

        # A like that is here already keeps its date.
        rows: list[tuple[UUID, str, datetime | None]] = []
        worked: list[bool] = []
        for like in likes:
            track_id = tracks.get(like.song.connector_track_identifier)
            worked.append(track_id is not None)
            if track_id is None:
                tally.failed.append(like.liked_at)
                continue
            tally.imported += 1
            rows += [
                (track_id, place, like.liked_at)
                for place in places
                if place not in liked.get(track_id, ())
            ]
        tally.failed_in_a_row = failures_in_a_row(tally.failed_in_a_row, worked)
        _ = await like_repo.save_track_likes_batch(rows, user_id=user_id)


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
        metrics.add("failed", len(tally.failed), "Could Not Import", significance=5)
    if tally.gave_up:
        result.metadata["error"] = (
            f"Stopped early: {tally.failed_in_a_row} songs in a row could not be stored"
        )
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
