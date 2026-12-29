"""Create a playlist on a service, with its twin in mixd.

The songs' ids come first, then the empty playlist, then mixd's playlist and its
link, and the songs last. So a run that fails half-way leaves a playlist that mixd
knows.
"""

from datetime import UTC, datetime

from attrs import define, evolve, field

from src.application.services.connector_push import (
    add_in_order,
    look_up_songs,
    refuse_incomplete,
    refuse_too_many,
    songs_to_push,
    without_gone_songs,
)
from src.application.services.playlist_write import PlaylistWrite, tell_what_is_there
from src.application.use_cases._shared.command_validators import (
    non_empty_string,
    validate_tracklist_has_tracks,
)
from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_writer,
)
from src.application.use_cases._shared.playlist_links import pull_where_mixd_cant_push
from src.application.use_cases._shared.playlist_results import PlaylistChanges
from src.application.use_cases._shared.service_links import (
    PlaylistPlace,
    find_playlists,
)
from src.config import get_logger
from src.config.constants import PlaylistConstants
from src.domain.entities.playlist import ConnectorPlaylist, Playlist
from src.domain.entities.track import TrackList
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class CreateConnectorPlaylistCommand:
    """The songs and the name of a playlist to create on a service."""

    user_id: str
    tracklist: TrackList = field(validator=validate_tracklist_has_tracks)
    playlist_name: str = field(validator=non_empty_string)
    connector: str = field(validator=non_empty_string)
    playlist_description: str = "Created by Mixd"
    # Counts only for a service that offers the choice. Elsewhere it is private.
    public: bool = False
    # Counts only for a service that can't remove songs.
    max_new_songs: int = PlaylistConstants.MAX_NEW_SONGS


@define(frozen=True, slots=True)
class CreateConnectorPlaylistResult:
    """mixd's playlist, the service's id for its twin, and which songs got there."""

    playlist: Playlist
    connector: str
    external_playlist_id: str
    changes: PlaylistChanges
    place: PlaylistPlace


@define(slots=True)
class CreateConnectorPlaylistUseCase:
    """Create a playlist on a service and link it to a new playlist in mixd."""

    async def execute(
        self, command: CreateConnectorPlaylistCommand, uow: UnitOfWorkProtocol
    ) -> CreateConnectorPlaylistResult:
        """Create both playlists and add the songs that the service has.

        Raises:
            ConnectorActionRequiredError: If the user has to act first.
            PlaylistMayExistError: If the service gave no answer to the create.
            TooManyNewSongsError: If these are more songs than the command allows.
                Nothing was created.
            ConnectorSyncError: If nothing was created, or not every song was added.
        """
        service = command.connector
        songs = command.tracklist.tracks
        async with uow:
            writer = resolve_playlist_writer(service, uow)
            found = await look_up_songs(songs, service, uow, user_id=command.user_id)
            target = songs_to_push(
                found.songs, None, service, unanswered=found.unanswered
            )
            target = await without_gone_songs(target, service, uow)
            # A song can't be added later: the order would be another one.
            refuse_incomplete(target, service, so="no playlist was created")
            refuse_too_many(len(target.slots), command.max_new_songs, service, uow)

            offers_public = (
                default_connector_catalog().describe(service).public_playlist_note
                is not None
            )
            async with tell_what_is_there(
                PlaylistWrite(
                    service, command.playlist_name, "create", total=len(target.slots)
                ),
                uow,
                user_id=command.user_id,
            ) as write:
                made = await writer.create_playlist(
                    command.playlist_name,
                    command.playlist_description,
                    public=command.public and offers_public,
                )
                identifier = made.connector_playlist_identifier
                write.playlist = evolve(
                    made,
                    name=command.playlist_name,
                    description=command.playlist_description,
                    items=[],
                    tracks_known=False,
                )
                playlist = await self._store(command, write.playlist, uow)
                # The link is there, so a sync of it could add the songs as well.
                await uow.get_connector_playlist_repository().lock_for_write(
                    service, identifier, user_id=command.user_id
                )
                await add_in_order(write, identifier, target.slots, uow)
            places = await find_playlists(
                service, [identifier], uow, user_id=command.user_id
            )

        logger.info(
            "Connector playlist created",
            connector=service,
            external_playlist_id=identifier,
            playlist_id=playlist.id,
            tracks_added=len(target.slots),
            tracks_missing=len(target.missing),
        )
        return CreateConnectorPlaylistResult(
            playlist=playlist,
            connector=service,
            external_playlist_id=identifier,
            changes=PlaylistChanges(
                added=[target.songs[slot.song] for slot in target.slots],
                missing=target.missing,
            ),
            place=places[identifier],
        )

    @staticmethod
    async def _store(
        command: CreateConnectorPlaylistCommand,
        twin: ConnectorPlaylist,
        uow: UnitOfWorkProtocol,
    ) -> Playlist:
        """Store mixd's playlist, its link and what is known of the twin, and commit."""
        playlist = await uow.get_playlist_repository().save_playlist(
            Playlist.from_tracklist(
                name=command.playlist_name,
                tracklist=command.tracklist,
                user_id=command.user_id,
                added_at=datetime.now(UTC),
                description=command.playlist_description,
                connector_playlist_identifiers={
                    command.connector: twin.connector_playlist_identifier
                },
            )
        )
        _ = await uow.get_connector_playlist_repository().upsert_model(
            twin, user_id=command.user_id
        )
        await pull_where_mixd_cant_push(playlist.id, command.connector, uow)
        await uow.commit()
        return playlist
