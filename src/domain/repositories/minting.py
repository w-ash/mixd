"""The minting seam: what a caller asks for, and what the walk writes through."""

from collections.abc import Awaitable, Hashable, Mapping, Sequence
from typing import Protocol
from uuid import UUID

from attrs import define

from src.domain.entities.track import Track
from src.domain.matching.canonical_resolution import Described
from src.domain.matching.config import MatchingConfig
from src.domain.repositories.connector_record import (
    ConnectorRecordRepositoryProtocol,
)


@define(frozen=True, slots=True)
class MintSummary:
    """What one minting pass wrote.

    ``linked`` counts the track-side rows that gained an entity. Connector
    records are not counted: the connector-track writer stores them before the
    minter runs.
    """

    created: int = 0
    reused: int = 0
    linked: int = 0

    @property
    def empty(self) -> bool:
        return self == MintSummary()


class MinterProtocol[Source](Protocol):
    """Mint one kind of canonical entity from the ids connector payloads carry.

    Runs inside the caller's transaction and never touches the network.
    """

    def needs_pass(
        self,
        connector: str,
        sources: Sequence[Source],
        canonicals: Mapping[str, Track],
    ) -> bool:
        """Whether the batch claims anything its canonicals still lack.

        Pure. A caller asks before it opens a savepoint, so a batch with
        nothing for this recipe costs no query.
        """
        ...

    def mint(
        self,
        connector: str,
        sources: Sequence[Source],
        canonicals: Mapping[str, Track],
        *,
        user_id: str,
        config: MatchingConfig,
    ) -> Awaitable[MintSummary]:
        """Resolve each claimed connector id to a canonical, and link the tracks.

        ``canonicals`` maps each source's key to the canonical track it
        resolved to. ``config`` prices every planner decision. A batch that
        needs no pass issues no query.
        """
        ...


class MintingPort[Intake, Record, Desc, Entity](Protocol):
    """The writes one kind of entity gives the minting walk."""

    @property
    def records(self) -> ConnectorRecordRepositoryProtocol[Record, Entity]:
        """The entity's connector records and their mappings."""
        ...

    def settle_names(
        self, described: Sequence[Described[str, Desc]], *, user_id: str
    ) -> Awaitable[
        tuple[Sequence[Described[str, Desc]], Mapping[Hashable, Sequence[Entity]]]
    ]:
        """The descriptions whose name may decide, and the entities a name reaches.

        ``described`` are the claims on records that no entity holds. The
        entities are keyed by name key.
        """
        ...

    def save(self, entities: Sequence[Entity]) -> Awaitable[object]:
        """Insert the new canonical entities."""
        ...

    def discard(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[None]:
        """Delete entities saved in this transaction that no track will have."""
        ...

    def touch(self, entity_ids: Sequence[UUID], *, user_id: str) -> Awaitable[int]:
        """Stamp freshness on the reused entities, and count the ones still there.

        Those stay locked, and so stay there, until the transaction ends.
        """
        ...

    def link(
        self,
        intake: Intake,
        canonicals: Mapping[str, Track],
        owner_ids: Mapping[str, UUID],
        *,
        user_id: str,
    ) -> Awaitable[int]:
        """Point the canonicals at their entities, and return the rows filled.

        ``owner_ids`` maps each connector identifier to its canonical entity.
        A link already set is never moved.
        """
        ...

    def unjoined(
        self, entity_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[Sequence[UUID]]:
        """The new entities to discard, because :meth:`link` gave them nothing."""
        ...


__all__ = ["MintSummary", "MinterProtocol", "MintingPort"]
