"""The album minter: the shared minting walk over the album plan and port.

Both import paths reach it through ``uow.mint_canonicals()``.
"""

from collections.abc import Hashable, Mapping, Sequence
from typing import override
from uuid import UUID

from attrs import define

from src.domain.entities import Track
from src.domain.entities.album import Album
from src.domain.matching.album_resolution import (
    AlbumDescription,
    AlbumIntake,
    AlbumMintingPlan,
    AlbumSource,
    album_links,
    settle_names,
    strip_edition_qualifiers,
    tracks_named_only,
)
from src.domain.matching.canonical_resolution import Described
from src.domain.matching.config import MatchingConfig
from src.domain.repositories.album import AlbumConnectorRepositoryProtocol
from src.domain.repositories.minting import MinterProtocol, MintSummary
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

    async def settle_names(
        self, described: Sequence[Described[str, AlbumDescription]], *, user_id: str
    ) -> tuple[
        Sequence[Described[str, AlbumDescription]], Mapping[Hashable, Sequence[Album]]
    ]:
        """Look for the user's albums that have the names of the new ones."""
        titles = [
            strip_edition_qualifiers(item.description.title)
            for item in described
            if item.name_key is not None
        ]
        shelved = await self.uow.get_album_placement_repository().find_by_titles(
            titles, user_id=user_id
        )
        return settle_names(described, shelved)

    async def touch(self, entity_ids: Sequence[UUID], *, user_id: str) -> int:
        """Move ``updated_at`` on the reused albums."""
        return await self.uow.get_album_repository().touch(entity_ids, user_id=user_id)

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


@define(frozen=True, slots=True)
class AlbumNamer(MinterProtocol[AlbumSource]):
    """Places the tracks that only name an album. It never mints one."""

    uow: UnitOfWorkProtocol

    @override
    def needs_pass(
        self,
        connector: str,
        sources: Sequence[AlbumSource],
        canonicals: Mapping[str, Track],
    ) -> bool:
        """Whether a track without an album has a name for one and no id."""
        return bool(tracks_named_only(connector, sources, canonicals))

    @override
    async def mint(
        self,
        connector: str,
        sources: Sequence[AlbumSource],
        canonicals: Mapping[str, Track],
        *,
        user_id: str,
        config: MatchingConfig,
    ) -> MintSummary:
        """Put each track on the one album that has the name."""
        del config
        placed = await self.uow.get_album_placement_repository().place_by_name(
            tracks_named_only(connector, sources, canonicals), user_id=user_id
        )
        return MintSummary(linked=placed)


def album_minter(uow: UnitOfWorkProtocol) -> MinterProtocol[AlbumSource]:
    """The album instantiation of the minting walk."""
    return Minter(AlbumMintingPlan(), AlbumMintingPort(uow))


__all__ = ["AlbumNamer", "album_minter"]
