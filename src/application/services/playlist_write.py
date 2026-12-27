"""What a write to a service's playlist says when something ends it.

A create, an append and a replacement all run inside ``tell_what_is_there``. Whatever
stops them after the first request, the user reads what is at the service now.
"""

from asyncio import CancelledError
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial
from typing import Literal

from attrs import define, field

from src.config import get_logger
from src.domain.entities.playlist import ConnectorPlaylist
from src.domain.exceptions import (
    ConnectorActionRequiredError,
    ConnectorSyncError,
    DomainError,
)
from src.domain.playlist.edits import Sent, SentReport
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(slots=True)
class PlaylistWrite:
    """One write to a playlist, and how far it is."""

    service: str
    name: str
    kind: Literal["create", "append", "replace"]
    # None until the service has the playlist.
    playlist: ConnectorPlaylist | None = None
    # How many songs or edits it has to send.
    total: int = 0
    sent: Sent = field(factory=partial(Sent, 0))
    # How many entries the playlist had before songs were added.
    before: int = 0
    # How many it has when all edits are made.
    after_edits: int = 0

    @property
    def entries(self) -> int | None:
        """How many entries the playlist has now. None: nobody counted."""
        if self.kind != "replace":
            return self.before + self.sent.done
        return self.after_edits if self.sent == Sent(self.total) else None

    def reports(self, earlier: int = 0) -> SentReport:
        """What an adapter tells its progress to, after ``earlier`` songs."""
        return partial(self._report, earlier)

    def _report(self, earlier: int, sent: Sent) -> None:
        self.sent = Sent(earlier + sent.done, sent.in_doubt)

    @property
    def has_begun(self) -> bool:
        """True when something is at the service that wasn't, or may be."""
        created = self.kind == "create" and self.playlist is not None
        return created or self.sent != Sent(0)

    def told(self, reason: str | None = None) -> str:
        """What is there now, why the write ended, and what a second run would do."""
        if self.playlist is None:
            return (
                f"The playlist '{self.name}' may be there, so look before you run"
                " this again."
            )
        edits = self.kind == "replace"
        done = (
            f"{self.sent.done} of {self.total} "
            + ("edits were made in" if edits else "songs were added to")
            + f" '{self.name}'"
        )
        sentences = [f"{done}, then {reason.rstrip('.')}." if reason else f"{done}."]
        if self.sent.in_doubt:
            may = "may be made" if edits else "may be there"
            sentences.append(f"Up to {self.sent.in_doubt} more {may}.")
        if self.kind == "create":
            sentences.append(
                f"The playlist '{self.name}' is there. Running this again makes a"
                " second one."
            )
        elif not edits and self.has_begun:
            sentences.append(
                "Look at the playlist before you run this again, or songs can be"
                " added twice."
            )
        return " ".join(sentences)


@asynccontextmanager
async def tell_what_is_there(
    write: PlaylistWrite, uow: UnitOfWorkProtocol, *, user_id: str
) -> AsyncGenerator[PlaylistWrite]:
    """Run a write, store how many entries the playlist has after it, and commit.

    Raises:
        ConnectorActionRequiredError: If the user has to act first. It still says so,
            after what is there.
        ConnectorSyncError: If anything else ended the write after it had begun, or
            the service refused it.
        CancelledError: If the write was cut off. Its text says what is there.
    """
    try:
        yield write
        await _store(write, uow, user_id=user_id)
        await uow.commit()
    except CancelledError as error:
        if write.has_begun or write.playlist is None:
            error.args = (write.told(),)
        raise
    except ConnectorActionRequiredError as error:
        if write.has_begun:
            error.args = (f"{write.told()} {error}",)
            await _store_what_is_left(write, uow, user_id=user_id)
        raise
    except Exception as error:
        if write.playlist is None or not (
            write.has_begun or (write.total and isinstance(error, ConnectorSyncError))
        ):
            raise
        told = write.told(_reason(error))
        if write.has_begun:
            await _store_what_is_left(write, uow, user_id=user_id)
        raise ConnectorSyncError(write.service, told) from error


def _reason(error: Exception) -> str:
    if isinstance(error, ConnectorSyncError):
        return error.reason
    if isinstance(error, DomainError):
        return str(error)
    # A text of the database or of a library says nothing to a user.
    return "mixd ran into an error of its own"


async def _store(
    write: PlaylistWrite, uow: UnitOfWorkProtocol, *, user_id: str
) -> None:
    if write.playlist is not None and write.has_begun:
        await uow.get_connector_playlist_repository().record_write(
            write.playlist, write.entries, user_id=user_id
        )


async def _store_what_is_left(
    write: PlaylistWrite, uow: UnitOfWorkProtocol, *, user_id: str
) -> None:
    """Store the size after a write that broke off. The database can be what failed."""
    try:
        await _store(write, uow, user_id=user_id)
        await uow.commit()
    except Exception:
        logger.warning("Can't store what a write left at a service", exc_info=True)
