"""Replace the songs of a playlist on a service, or add to them.

The write itself is ``push_tracklist_to_connector``, which links use too.
"""

from attrs import define, field
from attrs.validators import min_len

from src.application.services.connector_push import push_tracklist_to_connector
from src.application.use_cases._shared.command_validators import (
    non_empty_string,
    validate_tracklist_has_tracks,
)
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_reader,
)
from src.application.use_cases._shared.playlist_results import PlaylistChanges
from src.application.use_cases._shared.service_links import (
    PlaylistPlace,
    find_playlists,
)
from src.config import get_logger
from src.config.constants import PlaylistConstants
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.entities.track import TrackList
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class UpdateConnectorPlaylistCommand:
    """Input for pushing a track collection to an external playlist."""

    user_id: str
    connector_playlist_identifier: ConnectorPlaylistIdentifier = field(
        validator=min_len(1)
    )
    new_tracklist: TrackList = field(validator=validate_tracklist_has_tracks)
    connector: str = field(validator=non_empty_string)
    append_mode: bool = False  # True=append new tracks, False=overwrite to match
    playlist_name: str | None = None  # optional name update
    playlist_description: str | None = None  # optional description update
    # Counts only for a service that can't remove songs.
    max_new_songs: int = PlaylistConstants.MAX_NEW_SONGS


@define(frozen=True, slots=True)
class UpdateConnectorPlaylistResult:
    """What the push did, song by song."""

    connector_playlist_identifier: ConnectorPlaylistIdentifier
    connector: str
    changes: PlaylistChanges
    place: PlaylistPlace


@define(slots=True)
class UpdateConnectorPlaylistUseCase:
    """Push a track collection to an external playlist via the shared primitive."""

    async def execute(
        self, command: UpdateConnectorPlaylistCommand, uow: UnitOfWorkProtocol
    ) -> UpdateConnectorPlaylistResult:
        """Write the songs.

        The playlist can be named by its link as well as by its id.
        """
        async with uow:
            identifier = ConnectorPlaylistIdentifier(
                resolve_playlist_reader(
                    command.connector, uow
                ).parse_playlist_identifier(command.connector_playlist_identifier)
            )
            push = await push_tracklist_to_connector(
                command.connector,
                identifier,
                command.new_tracklist,
                uow,
                user_id=command.user_id,
                append_mode=command.append_mode,
                name=command.playlist_name,
                description=command.playlist_description,
                max_new_songs=command.max_new_songs,
            )
            places = await find_playlists(
                command.connector, [identifier], uow, user_id=command.user_id
            )

        logger.info(
            "Connector playlist update completed",
            connector=command.connector,
            connector_playlist_identifier=identifier,
            append_mode=command.append_mode,
            tracks_added=len(push.changes.added),
            tracks_removed=len(push.changes.removed),
            tracks_moved=push.changes.moved,
            tracks_missing=len(push.changes.missing),
            tracks_unanswered=len(push.changes.unanswered),
        )
        return UpdateConnectorPlaylistResult(
            connector_playlist_identifier=identifier,
            connector=command.connector,
            changes=push.changes,
            place=places[identifier],
        )
