"""The one way in which mixd writes songs to a service's playlist.

A workflow and a link go through here, in the same steps: look up the ids that are
missing and store them, hold the playlist, read it as it is now, then write. The
adapters get the service's own ids, in the order in which the songs go out.
"""

from collections.abc import Mapping, Sequence
from uuid import UUID

from attrs import define, evolve, field

from src.application.services.connector_playlist_processing_service import convert_songs
from src.application.services.connector_playlist_sync_service import (
    fetch_connector_playlist,
)
from src.application.services.playlist_write import PlaylistWrite, tell_what_is_there
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_editor,
    resolve_playlist_reader,
    resolve_playlist_writer,
    resolve_track_conversion_connector,
)
from src.application.use_cases._shared.playlist_results import PlaylistChanges
from src.application.use_cases._shared.service_ids import (
    SongsOnService,
    settle_unanswered,
    with_service_ids,
)
from src.config import get_logger
from src.config.constants import PlaylistConstants
from src.domain.entities.playlist import ConnectorPlaylist
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.entities.track import Track, TrackList
from src.domain.exceptions import (
    ConnectorSyncError,
    PlaylistTracksUnavailableError,
    TooManyNewSongsError,
)
from src.domain.playlist.edits import (
    PlaylistSlot,
    Sent,
    plan_playlist_edits,
    plan_whole_song_edits,
)
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class RemotePlaylist:
    """A playlist as a service has it now, with mixd's songs for the entries it knows."""

    found: ConnectorPlaylist
    # By the id that the service has for them.
    songs: Mapping[str, Track]

    @property
    def slots(self) -> list[PlaylistSlot | None]:
        """Each entry in its place. ``None`` is one that mixd doesn't know."""
        slots: list[PlaylistSlot | None] = []
        for item in self.found.items:
            # The adapter couldn't read what stands in between.
            slots.extend([None] * (item.position - len(slots)))
            song = self.songs.get(item.connector_track_identifier)
            slots.append(
                None
                if song is None
                else PlaylistSlot(song.id, item.connector_track_identifier)
            )
        return slots


@define(frozen=True, slots=True)
class SongsToPush:
    """The songs that can go to a playlist, and those that can't."""

    slots: Sequence[PlaylistSlot]
    songs: Mapping[UUID, Track]
    missing: Sequence[Track]
    unanswered: Sequence[Track]


@define(frozen=True, slots=True)
class PushResult:
    """What a push did."""

    changes: PlaylistChanges = field(factory=PlaylistChanges)
    # The service's version of the playlist after the push, if it says one.
    snapshot_id: str | None = None


async def read_remote_playlist(
    playlist: ConnectorPlaylist, uow: UnitOfWorkProtocol, *, user_id: str
) -> RemotePlaylist:
    """Find mixd's songs for a fetched playlist. It stores none."""
    name = playlist.connector_name
    known = (
        await uow.get_connector_repository().find_tracks_by_connectors(
            [(name, song_id) for song_id in dict.fromkeys(playlist.track_ids)],
            user_id=user_id,
        )
        if playlist.items
        else {}
    )
    return RemotePlaylist(
        playlist, {song_id: song for (_, song_id), song in known.items()}
    )


def songs_to_push(
    songs: Sequence[Track],
    remote: RemotePlaylist | None,
    service: str,
    *,
    unanswered: Mapping[UUID, str] | None = None,
) -> SongsToPush:
    """Give each song the id to send it by. One that is there already has its own."""
    there = (
        {song.id: song_id for song_id, song in remote.songs.items()} if remote else {}
    )
    slots: list[PlaylistSlot] = []
    without_id: list[Track] = []
    for song in songs:
        song_id = song.connector_track_identifiers.get(service) or there.get(song.id)
        if song_id:
            slots.append(PlaylistSlot(song.id, song_id))
        else:
            without_id.append(song)
    asked_in_vain = unanswered or {}
    return SongsToPush(
        slots,
        {song.id: song for song in songs},
        missing=[song for song in without_id if song.id not in asked_in_vain],
        unanswered=[song for song in without_id if song.id in asked_in_vain],
    )


async def without_gone_songs(
    target: SongsToPush, service: str, uow: UnitOfWorkProtocol
) -> SongsToPush:
    """Ask the service for each song once more, and leave out what it doesn't have.

    An id that mixd stored can outlive its song.
    """
    there = await resolve_playlist_writer(service, uow).has_songs([
        slot.song_id for slot in target.slots
    ])
    known: list[PlaylistSlot] = []
    gone: list[Track] = []
    unanswered: list[Track] = []
    for slot in target.slots:
        match there.get(slot.song_id):
            case True:
                known.append(slot)
            case False:
                gone.append(target.songs[slot.song])
            case None:
                unanswered.append(target.songs[slot.song])
    return evolve(
        target,
        slots=known,
        missing=[*target.missing, *gone],
        unanswered=[*target.unanswered, *unanswered],
    )


def refuse_too_many(
    songs: int, most: int, service: str, uow: UnitOfWorkProtocol
) -> None:
    """Stop a step before it adds more songs than it may, where nobody can undo it.

    Raises:
        TooManyNewSongsError: If the service can't remove songs, and these are more
            than ``most``.
    """
    descriptor = uow.get_service_connector_provider().describe(service)
    if "playlist_sync" not in descriptor.capabilities and songs > most:
        raise TooManyNewSongsError(descriptor.display_name, songs, most)


async def look_up_songs(
    songs: Sequence[Track], service: str, uow: UnitOfWorkProtocol, *, user_id: str
) -> SongsOnService:
    """Find and store the ids that a service has for the songs. It commits."""
    writer = resolve_playlist_writer(service, uow)
    found = await with_service_ids(songs, service, writer, uow, user_id=user_id)
    return await settle_unanswered(found, service, writer, uow, user_id=user_id)


def refuse_incomplete(target: SongsToPush, service: str, *, so: str) -> None:
    """Stop a write that needs all songs at once, while some of them are in doubt.

    Raises:
        ConnectorSyncError: If a song got no answer, or none of the songs can go.
            ``so`` says what that means for the playlist.
    """
    songs = len(target.songs)
    if target.unanswered:
        raise ConnectorSyncError(
            service,
            f"the search for {len(target.unanswered)} of {songs} songs got no answer,"
            f" so {so}. Run it again",
        )
    if songs and not target.slots:
        raise ConnectorSyncError(service, f"it has none of the {songs} songs, so {so}")


async def hold_and_read(
    service: str,
    identifier: ConnectorPlaylistIdentifier,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    to_append: bool = False,
) -> RemotePlaylist:
    """Read a playlist that no other run can write to before the next commit.

    It stores nothing: other users would wait for the cached row until the push ends.

    Raises:
        ConnectorSyncError: If songs are ``to_append``, and the service shows none of
            those that mixd knows to be there.
        PlaylistTracksUnavailableError: If the service withholds the songs.
    """
    await uow.get_connector_playlist_repository().lock_for_write(
        service, identifier, user_id=user_id
    )
    playlist = await fetch_connector_playlist(service, identifier, uow, user_id=user_id)
    if not playlist.tracks_known:
        if not (to_append and playlist.maybe_empty):
            raise PlaylistTracksUnavailableError(service, playlist.name)
        if await uow.get_connector_playlist_repository().has_stored_songs(
            service, identifier, user_id=user_id
        ):
            raise ConnectorSyncError(
                service,
                f"mixd can't see the songs of '{playlist.name}' there, so nothing was"
                " added. Try again later",
            )
        playlist = evolve(playlist, tracks_known=True)
    return await read_remote_playlist(playlist, uow, user_id=user_id)


async def hold_for_replace(
    songs: Sequence[Track],
    service: str,
    identifier: ConnectorPlaylistIdentifier,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> tuple[RemotePlaylist, SongsToPush]:
    """Look up the songs, hold the playlist, and give both sides of a replacement.

    Raises:
        ConnectorSyncError: If a song got no answer, or none of the songs can go. The
            playlist would lose songs that nobody took out.
    """
    found = await look_up_songs(songs, service, uow, user_id=user_id)
    remote = await hold_and_read(service, identifier, uow, user_id=user_id)
    target = songs_to_push(found.songs, remote, service, unanswered=found.unanswered)
    refuse_incomplete(target, service, so="the playlist stays as it was")
    return remote, target


async def replace_songs(
    write: PlaylistWrite,
    remote: RemotePlaylist,
    target: SongsToPush,
    uow: UnitOfWorkProtocol,
) -> PushResult:
    """Make the songs of a playlist those of ``target``, in its order.

    Entries that mixd doesn't know stay.

    Raises:
        ConnectorSyncError: If an edit failed. The ones after it were not sent.
    """
    edits = plan_whole_song_edits(remote.slots, target.slots)
    changes = evolve(
        PlaylistChanges.from_edits(
            plan_playlist_edits(remote.slots, target.slots),
            {song.id: song for song in remote.songs.values()} | dict(target.songs),
        ),
        missing=target.missing,
    )
    if not edits:
        return PushResult(changes, remote.found.snapshot_id)
    write.total = len(edits)
    write.after_edits = (
        remote.found.entry_count + len(changes.added) - len(changes.removed)
    )
    outcome = await resolve_playlist_editor(write.service, uow).edit_playlist(
        remote.found.connector_playlist_identifier, edits, write.reports()
    )
    if outcome.error is not None:
        raise ConnectorSyncError(write.service, outcome.error)
    return PushResult(changes, outcome.snapshot_id)


async def add_in_order(
    write: PlaylistWrite,
    identifier: str,
    slots: Sequence[PlaylistSlot],
    uow: UnitOfWorkProtocol,
) -> None:
    """Add songs at the end of a playlist.

    A batch that got no answer isn't sent again. The playlist says whether it arrived.

    Raises:
        ConnectorSyncError: If not all songs are there, or nobody can tell.
    """
    writer = resolve_playlist_writer(write.service, uow)
    song_ids = [slot.song_id for slot in slots]
    write.total = len(song_ids)
    added = 0
    while added < len(song_ids):
        outcome = await writer.add_songs(
            identifier, song_ids[added:], write.reports(added)
        )
        added += outcome.added
        if outcome.error is None:
            return
        in_doubt = outcome.may_be_there
        if not in_doubt or not await _holds(
            write.service, identifier, write.before + added + in_doubt, uow
        ):
            raise ConnectorSyncError(write.service, outcome.error)
        added += in_doubt
        write.sent = Sent(added)


async def _holds(
    service: str, identifier: str, entries: int, uow: UnitOfWorkProtocol
) -> bool:
    """True when the service shows exactly so many entries in the playlist."""
    try:
        playlist = await resolve_playlist_reader(service, uow).get_playlist(identifier)
    except Exception:
        logger.warning("Can't tell whether the songs arrived", exc_info=True)
        return False
    return playlist.tracks_known and playlist.entry_count == entries


def _new_songs(
    remote: RemotePlaylist, target: SongsToPush, uow: UnitOfWorkProtocol
) -> list[PlaylistSlot]:
    """The songs that the playlist doesn't have, each once.

    It has a song under the same id, as the same song in mixd, or by its ISRC: a
    service can show a song under another id than the one it was added by.
    """
    service = remote.found.connector_name
    entries = convert_songs(
        remote.found.items, resolve_track_conversion_connector(service, uow)
    )
    seen: set[UUID | str] = {
        *remote.found.track_ids,
        *(song.id for song in remote.songs.values()),
        *(song.isrc for song in remote.songs.values() if song.isrc),
        *(entry.isrc for entry in entries.values() if entry.isrc),
    }
    new: list[PlaylistSlot] = []
    for slot in target.slots:
        names = {slot.song_id, slot.song, target.songs[slot.song].isrc} - {None}
        if seen.isdisjoint(names):
            new.append(slot)
        seen.update(name for name in names if name)
    return new


async def push_tracklist_to_connector(
    service: str,
    identifier: ConnectorPlaylistIdentifier,
    tracklist: TrackList,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    append_mode: bool = False,
    name: str | None = None,
    description: str | None = None,
    max_new_songs: int = PlaylistConstants.MAX_NEW_SONGS,
) -> PushResult:
    """Replace the songs of a playlist, or add the ones that it doesn't have. Commits.

    ``max_new_songs`` counts only for a service that can't remove songs.

    Raises:
        PlaylistNotEditableError: If the service only takes new songs, and this is
            more. Nothing was asked of the service then.
        TooManyNewSongsError: If these are more songs than ``max_new_songs`` to a
            service that can't remove them. Nothing was written.
        ConnectorActionRequiredError: If the user has to act first.
        ConnectorSyncError: If not everything was written, or if a replacement would
            leave out songs that got no answer. Nothing was written then.
    """
    updates = {
        key: value
        for key, value in (("name", name), ("description", description))
        if value
    }
    if updates or not append_mode:
        _ = resolve_playlist_editor(service, uow)

    if append_mode:
        found = await look_up_songs(tracklist.tracks, service, uow, user_id=user_id)
        remote = await hold_and_read(
            service, identifier, uow, user_id=user_id, to_append=True
        )
        target = songs_to_push(
            found.songs, remote, service, unanswered=found.unanswered
        )
        if not remote.found.can_add:
            raise ConnectorSyncError(
                service, f"songs can't be added to '{remote.found.name}' there"
            )
        target = await without_gone_songs(
            evolve(target, slots=_new_songs(remote, target, uow)), service, uow
        )
        refuse_too_many(len(target.slots), max_new_songs, service, uow)
    else:
        remote, target = await hold_for_replace(
            tracklist.tracks, service, identifier, uow, user_id=user_id
        )
    async with tell_what_is_there(
        PlaylistWrite(
            service,
            remote.found.name,
            "append" if append_mode else "replace",
            remote.found,
            before=remote.found.entry_count,
        ),
        uow,
        user_id=user_id,
    ) as write:
        if append_mode:
            await add_in_order(write, identifier, target.slots, uow)
            result = PushResult(
                PlaylistChanges(
                    added=[target.songs[slot.song] for slot in target.slots],
                    missing=target.missing,
                    unanswered=target.unanswered,
                )
            )
        else:
            result = await replace_songs(write, remote, target, uow)
        if updates:
            await resolve_playlist_editor(service, uow).update_playlist_metadata(
                identifier, updates
            )
    return result
