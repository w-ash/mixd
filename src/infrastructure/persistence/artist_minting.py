"""The artist minter: the shared minting walk over the artist plan and port.

Reached through ``uow.get_artist_minter()`` by both import paths and by the
``mint_artists`` operation.
"""

from collections.abc import Hashable, Mapping, Sequence
from uuid import UUID

from attrs import define

from src.domain.entities import Track
from src.domain.entities.artist import Artist
from src.domain.matching.artist_resolution import (
    ArtistCreditSource,
    ArtistDescription,
    ArtistIntake,
    ArtistMintingPlan,
    credit_links,
)
from src.domain.matching.canonical_resolution import Described
from src.domain.repositories.artist import ArtistConnectorRepositoryProtocol
from src.domain.repositories.minting import MinterProtocol
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.repositories._shared.minting import Minter


@define(frozen=True, slots=True)
class ArtistMintingPort:
    """The artist writes, through the unit of work's repositories."""

    uow: UnitOfWorkProtocol

    @property
    def records(self) -> ArtistConnectorRepositoryProtocol:
        """The connector-artist cache and the artist mappings."""
        return self.uow.get_artist_connector_repository()

    async def save(self, entities: Sequence[Artist]) -> list[Artist]:
        """Insert the new artists."""
        return await self.uow.get_artist_repository().save_artists(entities)

    async def discard(self, entity_ids: Sequence[UUID], *, user_id: str) -> None:
        """Delete artists whose claim was refused."""
        await self.uow.get_artist_repository().discard(entity_ids, user_id=user_id)

    async def settle_names(
        self, described: Sequence[Described[str, ArtistDescription]], *, user_id: str
    ) -> tuple[
        Sequence[Described[str, ArtistDescription]],
        Mapping[Hashable, Sequence[Artist]],
    ]:
        """No name reaches an artist here: enrichment is what compares them."""
        del user_id
        return described, {}

    async def touch(self, entity_ids: Sequence[UUID], *, user_id: str) -> int:
        """Move ``updated_at`` on the reused artists."""
        return await self.uow.get_artist_repository().touch(
            list(entity_ids), user_id=user_id
        )

    async def link(
        self,
        intake: ArtistIntake,
        canonicals: Mapping[str, Track],
        owner_ids: Mapping[str, UUID],
        *,
        user_id: str,
    ) -> int:
        """Fill ``track_artists.artist_id`` on the credits that name the artists."""
        links = credit_links(intake, canonicals, owner_ids)
        if not links:
            return 0
        return await self.uow.get_track_repository().set_credit_artist_ids(
            links, user_id=user_id
        )

    async def unjoined(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Sequence[UUID]:
        """None: a new artist stays, whether a credit took it or not."""
        del entity_ids, user_id
        return ()


def artist_minter(uow: UnitOfWorkProtocol) -> MinterProtocol[ArtistCreditSource]:
    """The artist instantiation of the minting walk."""
    return Minter(ArtistMintingPlan(), ArtistMintingPort(uow))


__all__ = ["artist_minter"]
