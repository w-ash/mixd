"""The album minter: the shared minting walk over the album plan and port.

Both import paths reach it through ``uow.mint_canonicals()``.
"""

from collections.abc import Mapping, Sequence
from uuid import UUID

from attrs import define

from src.domain.entities import Track
from src.domain.entities.album import Album
from src.domain.matching.album_resolution import (
    AlbumIntake,
    AlbumMintingPlan,
    AlbumSource,
    album_links,
)
from src.domain.repositories.album import AlbumConnectorRepositoryProtocol
from src.domain.repositories.minting import MinterProtocol
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.repositories._shared.minting import Minter


@define(frozen=True, slots=True)
class AlbumMintingPort:
    """The album writes, through the unit of work's repositories."""

    uow: UnitOfWorkProtocol

    @property
    def records(self) -> AlbumConnectorRepositoryProtocol:
        """The connector-album cache and the album mappings."""
        return self.uow.get_album_connector_repository()

    async def save(self, entities: Sequence[Album]) -> None:
        """Insert the new albums and their credits."""
        await self.uow.get_album_repository().save_albums(entities)

    async def discard(self, entity_ids: Sequence[UUID], *, user_id: str) -> None:
        """Delete new albums that no track is on."""
        await self.uow.get_album_repository().discard(entity_ids, user_id=user_id)

    async def touch(self, entity_ids: Sequence[UUID], *, user_id: str) -> None:
        """Move ``updated_at`` on the reused albums."""
        await self.uow.get_album_repository().touch(entity_ids, user_id=user_id)

    async def link(
        self,
        intake: AlbumIntake,
        canonicals: Mapping[str, Track],
        owner_ids: Mapping[str, UUID],
        *,
        user_id: str,
    ) -> int:
        """Put the tracks on their albums, then link the albums' credits.

        In that order: an album's tracks are part of the evidence for its
        artists.
        """
        albums = self.uow.get_album_repository()
        placements = album_links(intake, canonicals, owner_ids)
        placed = await albums.set_track_albums(placements, user_id=user_id)
        _ = await albums.link_credit_artists(
            sorted(set(placements.values())), user_id=user_id
        )
        return placed

    async def unjoined(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Sequence[UUID]:
        """The new albums that have no track."""
        tracks = await self.uow.get_album_repository().count_tracks_by_album(
            entity_ids, user_id=user_id
        )
        return [album_id for album_id in entity_ids if not tracks.get(album_id)]


def album_minter(uow: UnitOfWorkProtocol) -> MinterProtocol[AlbumSource]:
    """The album instantiation of the minting walk."""
    return Minter(AlbumMintingPlan(), AlbumMintingPort(uow))


__all__ = ["album_minter"]
