"""Use case for listing, searching, and sorting stored playlists.

Application layer that coordinates domain operations through dependency injection
and UnitOfWork pattern, without direct infrastructure dependencies.
"""

from attrs import define

from src.domain.entities import Playlist
from src.domain.repositories.playlist import DEFAULT_PLAYLIST_SORT, PlaylistSortBy
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class ListPlaylistsCommand:
    """Command for listing playlists, scoped to the authenticated user.

    ``query`` keeps the playlists whose name contains it, in any case.
    """

    user_id: str
    query: str | None = None
    sort_by: PlaylistSortBy = DEFAULT_PLAYLIST_SORT


@define(frozen=True, slots=True)
class ListPlaylistsResult:
    """Result of listing playlists operation."""

    playlists: list[Playlist]
    total_count: int

    @property
    def has_playlists(self) -> bool:
        """Check if any playlists were found."""
        return self.total_count > 0


@define(slots=True)
class ListPlaylistsUseCase:
    """Use case for retrieving the stored playlists that match."""

    async def execute(
        self, command: ListPlaylistsCommand, uow: UnitOfWorkProtocol
    ) -> ListPlaylistsResult:
        """Execute the playlist listing operation.

        Args:
            command: The owner, and the optional search and sort.
            uow: Unit of work for repository access.

        Returns:
            ListPlaylistsResult containing playlists and metadata.
        """
        async with uow:
            playlist_repo = uow.get_playlist_repository()
            playlists = await playlist_repo.list_all_playlists(
                user_id=command.user_id,
                query=command.query,
                sort_by=command.sort_by,
            )

            return ListPlaylistsResult(
                playlists=playlists,
                total_count=len(playlists),
            )
