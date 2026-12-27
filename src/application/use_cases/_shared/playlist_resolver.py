"""Shared playlist and playlist-link resolution logic for use cases.

Resolves playlist IDs (internal UUID or external connector string) and
playlist-link IDs into domain entities. Used by CRUD and sync use cases.
Also hosts the ownership-gate + single-mutation envelope for link edits.
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

from src.config import get_logger
from src.domain.entities.playlist import Playlist
from src.domain.entities.playlist_link import PlaylistLink
from src.domain.exceptions import NotFoundError
from src.domain.repositories.playlist import PlaylistLinkRepositoryProtocol
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


async def resolve_playlist(
    playlist_id: str,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    connector: str | None = None,
) -> Playlist | None:
    """Find one of the user's playlists. None if there is no such playlist.

    ``playlist_id`` is mixd's own id. With a ``connector`` it is that service's id
    of a playlist that is linked to the one to find.
    """
    playlist_repo = uow.get_playlist_repository()
    if connector is not None:
        return await playlist_repo.get_playlist_by_connector(
            connector, playlist_id, user_id=user_id, raise_if_not_found=False
        )
    try:
        return await playlist_repo.get_playlist_by_id(
            UUID(playlist_id), user_id=user_id
        )
    except ValueError, NotFoundError:
        return None


async def require_playlist(
    playlist_id: str,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    connector: str | None = None,
) -> Playlist:
    """As ``resolve_playlist``, for a caller that needs the playlist.

    Raises:
        NotFoundError: If there is no such playlist.
    """
    playlist = await resolve_playlist(
        playlist_id, uow, user_id=user_id, connector=connector
    )
    if playlist is None:
        raise NotFoundError(f"Playlist with ID {playlist_id} not found")
    return playlist


async def require_owned_playlist(
    playlist_id: UUID,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> None:
    """Assert the user owns a playlist, without loading it.

    The ownership gate for callers that hold a real UUID and discard the
    entity — an existence + ownership predicate, so the row's tracks and
    metadata never leave the database.

    Args:
        playlist_id: The canonical playlist UUID.
        uow: Unit of work for repository access.
        user_id: Authenticated user ID for ownership scoping.

    Raises:
        NotFoundError: If the playlist does not exist or belongs to
            another user.
    """
    playlist_repo = uow.get_playlist_repository()
    if not await playlist_repo.is_owned_by(playlist_id, user_id=user_id):
        raise NotFoundError(f"Playlist with ID {playlist_id} not found")


async def require_playlist_link(
    link_id: UUID,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    playlist_id: UUID | None = None,
) -> PlaylistLink:
    """Fetch a playlist link and verify the user owns its parent playlist.

    Common gate for delete, update, and sync link use cases. Raises
    ``NotFoundError`` if the link doesn't exist or the parent playlist
    belongs to a different user.

    Args:
        link_id: The playlist link UUID.
        uow: Unit of work for repository access.
        user_id: Authenticated user ID for ownership scoping.
        playlist_id: Parent playlist the caller addressed the link under.
            When given, a link belonging to a different playlist is reported
            as missing — callers that address links by nested route
            (``/playlists/{playlist_id}/links/{link_id}``) must pass it so the
            URL cannot name one playlist and act on another's link. Callers
            that address a link by ID alone (CLI, chat tools) omit it.

    Returns:
        The validated playlist link.

    Raises:
        NotFoundError: If the link or its parent playlist is not found
            (or belongs to another user), or the link belongs to a playlist
            other than ``playlist_id``.
    """
    link_repo = uow.get_playlist_link_repository()
    link = await link_repo.get_link(link_id)
    if link is None or (playlist_id is not None and link.playlist_id != playlist_id):
        raise NotFoundError(f"Playlist link {link_id} not found")
    # Ownership check: raises NotFoundError for a wrong-user parent playlist
    await require_owned_playlist(link.playlist_id, uow, user_id=user_id)
    return link


async def mutate_owned_link[ResultT](
    link_id: UUID,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    playlist_id: UUID | None = None,
    mutate: Callable[[PlaylistLinkRepositoryProtocol], Awaitable[ResultT | None]],
) -> ResultT:
    """Ownership-gate a playlist link, apply one mutation, and commit.

    The shared envelope for single-mutation link edits (update direction,
    delete): ``require_playlist_link`` gate → one repo call → commit. A falsy
    mutation result means the row vanished between gate and mutation — raised
    as ``NotFoundError``, and nothing commits.

    Args:
        link_id: The playlist link UUID (from the request URL).
        uow: Unit of work; this helper owns the transaction envelope.
        user_id: Authenticated user ID for ownership scoping.
        playlist_id: Parent playlist scope, forwarded to
            ``require_playlist_link``.
        mutate: Single repository call to apply, given the link repo.

    Returns:
        The mutation's (truthy) result.

    Raises:
        NotFoundError: If the link doesn't exist, belongs to another user or
            another playlist, or the mutation reports no affected row.
    """
    async with uow:
        await require_playlist_link(
            link_id, uow, user_id=user_id, playlist_id=playlist_id
        )
        result = await mutate(uow.get_playlist_link_repository())
        if not result:
            raise NotFoundError(f"Playlist link {link_id} not found")
        await uow.commit()
        return result
