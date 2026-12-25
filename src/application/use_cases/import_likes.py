"""Bring the songs that the user likes on a service into the library.

Works for any connector that declares ``likes_import``. Likes are only added: a
song that the user no longer likes there keeps its like here.
"""

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Self

from attrs import Factory, define, evolve

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.after_import import complete_after_import
from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_resolver import resolve_likes_reader
from src.config import get_logger
from src.domain.entities import OperationResult, SyncCheckpoint
from src.domain.entities.likes import LikesPage
from src.domain.entities.operations import UNSET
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
_CLOCK_MARGIN = timedelta(minutes=1)


@define(frozen=True, slots=True)
class ImportLikesCommand:
    """Whose likes to import, and from where."""

    user_id: str
    connector: str
    # The most songs to like. None: all.
    max_imports: int | None = None
    # Read the whole list, also what an earlier import has read.
    force: bool = False


@define(frozen=True, slots=True)
class _PageOutcome:
    """What one page of likes brought."""

    imported: int
    already_liked: int
    # The service's ids of the songs that could not be stored.
    failed: frozenset[str]
    # The limit left some of its songs out.
    cut: bool


@define(frozen=True, slots=True)
class _Mark:
    """How far the imports have read.

    The checkpoint's cursor holds it, because ``last_timestamp`` is also set by an
    import that failed half-way.
    """

    # When the last import began that read every like. None: there was none.
    read_until: datetime | None = None
    # Which songs the import after it could not store, as a digest.
    failed: str = ""

    @classmethod
    def of(cls, checkpoint: SyncCheckpoint) -> Self:
        moment, _, failed = (checkpoint.cursor or "").partition("|")
        try:
            return cls(datetime.fromisoformat(moment), failed)
        except ValueError:
            return cls(None, failed)

    def after(self, began_at: datetime, failed: Collection[str]) -> Self:
        """The mark after an import that read as far as this one asks.

        A song that failed is tried once more: the next import reads as far back
        again. If the same songs fail then, waiting for them would make every
        import read the whole list.
        """
        digest = sha256("\n".join(sorted(failed)).encode()).hexdigest()[:16]
        if not failed or digest == self.failed:
            return evolve(self, read_until=began_at, failed="")
        return evolve(self, failed=digest)

    @property
    def cursor(self) -> str:
        moment = self.read_until.isoformat() if self.read_until else ""
        return f"{moment}|{self.failed}"


def _reaches_back_to(moment: datetime, page: LikesPage) -> bool:
    return any(like.liked_at and like.liked_at < moment for like in page.songs)


@define(slots=True)
class ImportLikesUseCase:
    """Reads a service's likes, page by page, and adds what is missing here.

    Where the service lists the newest like first, an import stops at the first one
    that is older than the last complete import. Songs that are liked here already
    are no reason to stop: they can be likes that mixd itself sent there, with the
    user's own behind them.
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
                imported, already_liked, failed = await self._read_all(
                    command,
                    uow,
                    emitter,
                    operation_id,
                    newest_first=newest_first,
                )
                await uow.commit()
                await complete_after_import(uow, user_id=command.user_id)
                return _summary(
                    f"{service.display_name} Likes Import",
                    imported=imported,
                    already_liked=already_liked,
                    failed=len(failed),
                )

    async def _read_all(
        self,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        emitter: ProgressEmitter,
        operation_id: str,
        *,
        newest_first: bool,
    ) -> tuple[int, int, set[str]]:
        """Read page after page; count the imported and already liked, name the failed."""
        reader = resolve_likes_reader(command.connector, uow)
        checkpoints = uow.get_checkpoint_repository()
        checkpoint = await checkpoints.get_or_create_sync_checkpoint(
            user_id=command.user_id, service=command.connector, entity_type="likes"
        )
        began_at = datetime.now(UTC) - _CLOCK_MARGIN
        mark = _Mark.of(checkpoint)
        read_until = None if command.force or not newest_first else mark.read_until

        imported = already_liked = pages = 0
        failed: set[str] = set()
        remote_total: int | None = None
        cursor: str | None = None
        while True:
            pages += 1
            await emitter.emit_progress(
                create_progress_event(
                    operation_id,
                    current=imported + already_liked,
                    total=remote_total,
                    message=f"Fetching batch {pages}...",
                )
            )
            page = await reader.get_likes(cursor)
            remote_total = remote_total if page.total is None else page.total
            outcome = await self._save_page(
                page,
                command,
                uow,
                room=command.max_imports and command.max_imports - imported,
            )
            imported += outcome.imported
            already_liked += outcome.already_liked
            failed |= outcome.failed

            at_the_end = page.cursor is None or (
                read_until is not None and _reaches_back_to(read_until, page)
            )
            read_all = at_the_end and not outcome.cut
            checkpoint = await checkpoints.save_sync_checkpoint(
                checkpoint.with_update(
                    timestamp=datetime.now(UTC),
                    cursor=mark.after(began_at, failed).cursor if read_all else UNSET,
                    remote_total=UNSET if remote_total is None else remote_total,
                )
            )
            await commit_batch(uow)
            if at_the_end or imported == command.max_imports:
                break
            cursor = page.cursor

        logger.info(
            "Likes import finished",
            connector=command.connector,
            pages=pages,
            imported=imported,
            already_liked=already_liked,
            failed=len(failed),
        )
        return imported, already_liked, failed

    async def _save_page(
        self,
        page: LikesPage,
        command: ImportLikesCommand,
        uow: UnitOfWorkProtocol,
        *,
        room: int | None,
    ) -> _PageOutcome:
        """Like the songs of one page here, at most ``room`` of them."""
        service, user_id = command.connector, command.user_id
        like_repo = uow.get_like_repository()
        likes = {like.song.connector_track_identifier: like for like in page.songs}

        found = await uow.get_connector_repository().find_tracks_by_connectors(
            [(service, identifier) for identifier in likes], user_id=user_id
        )
        known = {identifier: track for (_, identifier), track in found.items()}
        places = [service, "mixd"]
        liked_on = await like_repo.get_liked_status_batch(
            [track.id for track in known.values()], places, user_id=user_id
        )
        missing = [
            identifier
            for identifier in likes
            if identifier not in known
            or len(liked_on.get(known[identifier].id, ())) < len(places)
        ]
        taken = missing[:room]

        # The payload can name the album that the stored record does not.
        if on_no_album := [
            likes[identifier].song
            for identifier, track in known.items()
            if track.album_id is None
        ]:
            _ = await self.resolution.ingest_isolating(
                service, on_no_album, uow, user_id=user_id, describe="likes"
            )

        tracks = {
            identifier: known[identifier].id
            for identifier in taken
            if identifier in known
        }
        failed: frozenset[str] = frozenset()
        if new := [likes[i].song for i in taken if i not in known]:
            ingested, refused = await self.resolution.ingest_isolating(
                service, new, uow, user_id=user_id, describe="likes"
            )
            failed = frozenset(song.connector_track_identifier for song in refused)
            tracks |= {
                track.connector_track_identifiers[service]: track.id
                for track in ingested
            }
            # A new record can turn out to be a song that is liked already.
            liked_on |= await like_repo.get_liked_status_batch(
                [track.id for track in ingested], places, user_id=user_id
            )

        # A like that is here already keeps its date.
        _ = await like_repo.save_track_likes_batch(
            [
                (track_id, place, likes[identifier].liked_at)
                for identifier, track_id in tracks.items()
                for place in places
                if place not in liked_on.get(track_id, ())
            ],
            user_id=user_id,
        )
        return _PageOutcome(
            imported=len(tracks),
            already_liked=len(likes) - len(missing),
            failed=failed,
            cut=len(taken) < len(missing),
        )


def _summary(
    name: str, *, imported: int, already_liked: int, failed: int
) -> OperationResult:
    result = OperationResult(operation_name=name)
    metrics = result.summary_metrics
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
    if failed:
        metrics.add("failed", failed, "Could Not Import", significance=5)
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
