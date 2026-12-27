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
    refuse_too_many,
    songs_to_push,
    without_gone_songs,
)
from src.application.use_cases._shared.command_validators import (
    non_empty_string,
    validate_tracklist_has_tracks,
)
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_writer,
)
from src.application.use_cases._shared.playlist_links import pull_where_mixd_cant_push
from src.application.use_cases._shared.playlist_results import PlaylistChanges
from src.config import get_logger
from src.config.constants import PlaylistConstants
from src.domain.entities.playlist import ConnectorPlaylist, Playlist
from src.domain.entities.track import TrackList
from src.domain.exceptions import ConnectorSyncError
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
    # Counts only for a service that can't remove songs.
    max_new_songs: int = PlaylistConstants.MAX_NEW_SONGS


@define(frozen=True, slots=True)
class CreateConnectorPlaylistResult:
    """mixd's playlist, the service's id for its twin, and which songs got there."""

    playlist: Playlist
    connector: str
    external_playlist_id: str
    changes: PlaylistChanges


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
            if target.unanswered:
                # They can't be added later: the order would be another one.
                raise ConnectorSyncError(
                    service,
                    f"the search for {len(target.unanswered)} of {len(songs)} songs got"
                    " no answer, so no playlist was created. Run it again",
                )
            if not target.slots:
                raise ConnectorSyncError(
                    service,
                    f"it has none of the {len(songs)} songs, so no playlist was created",
                )

            refuse_too_many(len(target.slots), command.max_new_songs, service, uow)

            identifier = await writer.create_playlist(
                command.playlist_name, command.playlist_description
            )
            twin = ConnectorPlaylist(
                connector_name=service,
                connector_playlist_identifier=identifier,
                name=command.playlist_name,
                description=command.playlist_description,
                tracks_known=False,
            )
            playlist = await self._store(command, twin, uow)
            try:
                await add_in_order(
                    service, identifier, target.slots, uow, there_before=0
                )
            except ConnectorSyncError as error:
                raise ConnectorSyncError(
                    service,
                    f"{error.reason} The playlist '{command.playlist_name}' is there."
                    " Running this again makes a second one",
                ) from error
            _ = await uow.get_connector_playlist_repository().upsert_model(
                evolve(twin, track_count=len(target.slots)), user_id=command.user_id
            )
            await uow.commit()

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
