"""The direction of a link that nobody chose one for."""

from uuid import UUID

from src.domain.entities.playlist_link import SyncDirection
from src.domain.repositories.uow import UnitOfWorkProtocol


async def pull_where_mixd_cant_push(
    playlist_id: UUID, service: str, uow: UnitOfWorkProtocol
) -> None:
    """Make a new link pull, if the service can't take a push.

    A playlist that is saved with a service's id gets a link, and the link pushes
    unless somebody says otherwise. The caller commits.
    """
    descriptor = uow.get_service_connector_provider().describe(service)
    if "playlist_sync" in descriptor.capabilities:
        return
    links = uow.get_playlist_link_repository()
    for link in await links.get_links_for_playlist(playlist_id):
        if link.connector_name == service:
            _ = await links.update_link_direction(link.id, SyncDirection.PULL)
