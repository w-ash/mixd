"""Create a link between a canonical playlist and an external service playlist.

Validates that both the canonical playlist and the external playlist exist before
creating the mapping. The external playlist is fetched and cached as a
DBConnectorPlaylist for future sync operations.
"""

from uuid import UUID

from attrs import define, field
from attrs.validators import min_len

from src.application.services.connector_playlist_sync_service import (
    sync_connector_playlist,
)
from src.application.use_cases._shared.command_validators import non_empty_string
from src.application.use_cases._shared.connector_resolver import (
    resolve_playlist_editor,
    resolve_playlist_reader,
)
from src.application.use_cases._shared.playlist_resolver import (
    require_owned_playlist,
)
from src.application.use_cases._shared.service_links import (
    PlaylistPlace,
    find_linked_playlists,
)
from src.config import get_logger
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection, SyncStatus
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class CreatePlaylistLinkCommand:
    """Input for creating a playlist link."""

    user_id: str
    playlist_id: UUID
    connector: str = field(validator=non_empty_string)
    connector_playlist_identifier: ConnectorPlaylistIdentifier = field(
        validator=min_len(1)
    )
    # PULL by default — see PlaylistLink.sync_direction (keep pulling from the
    # connector the user just linked, not overwrite it with an empty canonical).
    sync_direction: SyncDirection = SyncDirection.PULL


@define(frozen=True, slots=True)
class CreatePlaylistLinkResult:
    """Output: the created link, and how to open the service's playlist."""

    link: PlaylistLink
    place: PlaylistPlace


@define(slots=True)
class CreatePlaylistLinkUseCase:
    """Create a new link between a canonical and external playlist.

    Steps:
    1. Verify canonical playlist exists
    2. Resolve and validate connector
    3. Parse the external playlist identifier (URL/URI → raw ID)
    4. Fetch the external playlist into the cache (immediate validation)
    5. Create DBPlaylistMapping with sync_direction
    """

    async def execute(
        self, command: CreatePlaylistLinkCommand, uow: UnitOfWorkProtocol
    ) -> CreatePlaylistLinkResult:
        async with uow:
            # 1. Verify canonical playlist exists
            await require_owned_playlist(
                command.playlist_id, uow, user_id=command.user_id
            )

            # 2. Resolve connector (raises if it can't do what the link is for)
            if command.sync_direction is SyncDirection.PUSH:
                _ = resolve_playlist_editor(command.connector, uow)
            connector = resolve_playlist_reader(command.connector, uow)

            # 3. Parse identifier (URL/URI/raw → raw ID)
            raw_id = connector.parse_playlist_identifier(
                command.connector_playlist_identifier
            )

            # 4. Fetch and cache the external playlist (validates access)
            logger.info(
                "Validating external playlist",
                connector=command.connector,
                external_id=raw_id,
            )
            connector_playlist = await sync_connector_playlist(
                command.connector,
                ConnectorPlaylistIdentifier(raw_id),
                uow,
                user_id=command.user_id,
            )

            # 5. Create the link
            link = PlaylistLink(
                playlist_id=command.playlist_id,
                connector_name=command.connector,
                connector_playlist_identifier=raw_id,
                connector_playlist_name=connector_playlist.name,
                sync_direction=command.sync_direction,
                sync_status=SyncStatus.NEVER_SYNCED,
            )

            link_repo = uow.get_playlist_link_repository()
            created_link = await link_repo.create_link(link, user_id=command.user_id)

            await uow.commit()

            logger.info(
                "Playlist link created",
                playlist_id=command.playlist_id,
                connector=command.connector,
                external_id=raw_id,
                direction=command.sync_direction.value,
            )

            places = await find_linked_playlists(
                [created_link], uow, user_id=command.user_id
            )
            return CreatePlaylistLinkResult(created_link, places[created_link.id])
