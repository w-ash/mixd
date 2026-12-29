"""List all connector links for a canonical playlist."""

from collections.abc import Mapping
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.playlist_resolver import (
    require_owned_playlist,
)
from src.application.use_cases._shared.service_links import (
    PlaylistPlace,
    find_linked_playlists,
)
from src.domain.entities.playlist_link import PlaylistLink
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class ListPlaylistLinksCommand:
    """Input: which playlist to list links for."""

    user_id: str
    playlist_id: UUID


@define(frozen=True, slots=True)
class ListPlaylistLinksResult:
    """Output: the links found, and by id how to open the service's playlist."""

    links: list[PlaylistLink]
    places: Mapping[UUID, PlaylistPlace]


@define(slots=True)
class ListPlaylistLinksUseCase:
    """Query all connector links for a canonical playlist."""

    async def execute(
        self, command: ListPlaylistLinksCommand, uow: UnitOfWorkProtocol
    ) -> ListPlaylistLinksResult:
        async with uow:
            await require_owned_playlist(
                command.playlist_id, uow, user_id=command.user_id
            )

            link_repo = uow.get_playlist_link_repository()
            links = await link_repo.get_links_for_playlist(command.playlist_id)
            return ListPlaylistLinksResult(
                links=links,
                places=await find_linked_playlists(links, uow, user_id=command.user_id),
            )
