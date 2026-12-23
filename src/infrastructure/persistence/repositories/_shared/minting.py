"""The import-path minting walk: connector ids to canonical entities.

The connector-track writer has already stored the records a batch's payloads
name. The walk reads those records back, mints an entity where none holds the
id yet, claims the mapping that says so, and links the canonical tracks. It
runs in the track write's transaction. Every decision is the domain's
(``domain.matching.minting``); the walk only sequences the repository calls.
"""

from collections.abc import Hashable, Mapping, Sequence, Set as AbstractSet
from datetime import UTC, datetime
from uuid import UUID

from attrs import define

from src.domain.entities import Track
from src.domain.matching.canonical_resolution import Described
from src.domain.matching.config import MatchingConfig
from src.domain.matching.minting import (
    Identified,
    MintingPlan,
    MintIntake,
    MintSource,
    MintWrites,
    mint_intake,
    mint_writes,
)
from src.domain.repositories.minting import MintingPort, MintSummary


@define(frozen=True, slots=True)
class Minter[
    Source: MintSource,
    Intake: MintIntake,
    Record: Identified,
    Desc,
    Entity: Identified,
]:
    """The one walk, over an entity's plan and its port."""

    plan: MintingPlan[Source, Intake, Record, Desc, Entity]
    port: MintingPort[Intake, Record, Desc, Entity]

    def needs_pass(
        self,
        connector: str,
        sources: Sequence[Source],
        canonicals: Mapping[str, Track],
    ) -> bool:
        """Whether the batch claims anything its canonicals still lack."""
        intake = mint_intake(self.plan, connector, sources, canonicals)
        return bool(intake.identifiers)

    async def mint(
        self,
        connector: str,
        sources: Sequence[Source],
        canonicals: Mapping[str, Track],
        *,
        user_id: str,
        config: MatchingConfig,
    ) -> MintSummary:
        """Read the records, probe their owners, decide, and persist.

        Tables are locked in one order: the entities, their mappings, then the
        track links. Enrichment writes them in the same order, so the two never
        hold them crosswise.

        Enrichment can join a reused entity to another between the read and the
        lock. The locks show which entities are still there, and the batch is
        decided again when one is not.

        A claim that another transaction won first is refused, and only the
        claim itself can report that. Its links go to the holder. An entity
        minted for refused claims alone is deleted. One that no track joined is
        deleted too: a track can be on an album by now that its ``canonicals``
        entry lacks.
        """
        intake = mint_intake(self.plan, connector, sources, canonicals)
        if not intake.identifiers:
            return MintSummary()

        records = self.port.records
        stored = await records.find_records(connector, intake.identifiers)
        if not stored:
            return MintSummary()
        owners, writes = await self._decide(
            intake, stored, connector=connector, user_id=user_id, config=config
        )
        if not await self._lock_reused(writes, user_id=user_id):
            owners, writes = await self._decide(
                intake, stored, connector=connector, user_id=user_id, config=config
            )
            _ = await self._lock_reused(writes, user_id=user_id)

        if writes.entities:
            _ = await self.port.save(writes.entities)
        owner_ids = writes.owner_ids
        refused: AbstractSet[UUID] = frozenset()
        if writes.mapping_rows:
            held = (await records.claim_mappings(writes.mapping_rows)).held
            if held:
                owner_ids = {
                    identifier: held.get(stored[identifier].id, owner_id)
                    for identifier, owner_id in owner_ids.items()
                }
                refused = {entity.id for entity in writes.entities} - {
                    *owner_ids.values()
                }
                if refused:
                    await self.port.discard(sorted(refused), user_id=user_id)
        if owners:
            await records.touch_last_seen(connector, list(owners), user_id=user_id)
        linked = await self.port.link(intake, canonicals, owner_ids, user_id=user_id)
        new = [entity.id for entity in writes.entities if entity.id not in refused]
        unjoined = await self.port.unjoined(new, user_id=user_id) if new else ()
        if unjoined:
            await self.port.discard(unjoined, user_id=user_id)
        return MintSummary(
            created=len(new) - len(unjoined),
            reused=len(writes.reused) + len(refused),
            linked=linked,
        )

    async def _lock_reused(self, writes: MintWrites[Entity], *, user_id: str) -> bool:
        """Touch the reused entities. False when one of them is gone."""
        if not writes.reused:
            return True
        touched = await self.port.touch(writes.reused, user_id=user_id)
        return touched == len(writes.reused)

    async def _decide(
        self,
        intake: Intake,
        stored: Mapping[str, Record],
        *,
        connector: str,
        user_id: str,
        config: MatchingConfig,
    ) -> tuple[Mapping[UUID, Entity], MintWrites[Entity]]:
        """Who owns the records now, and what the batch writes. Writes nothing."""
        owners = await self.port.records.find_owners_by_record_ids(
            [record.id for record in stored.values()], user_id=user_id
        )
        described = self.plan.describe(intake, stored)
        unowned = [item for item in described if stored[item.key].id not in owners]
        named: Sequence[Described[str, Desc]] = ()
        name_owners: Mapping[Hashable, Sequence[Entity]] = {}
        if unowned:
            named, name_owners = await self.port.settle_names(unowned, user_id=user_id)
        settled = {item.key: item for item in named}
        return owners, mint_writes(
            self.plan,
            [settled.get(item.key, item) for item in described],
            stored,
            owners,
            name_owners=name_owners,
            connector=connector,
            user_id=user_id,
            config=config,
            now=datetime.now(UTC),
        )


__all__ = ["Minter"]
