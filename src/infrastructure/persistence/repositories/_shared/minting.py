"""The import-path minting walk: connector ids to canonical entities.

The connector-track writer has already stored the records a batch's payloads
name. The walk reads those records back, mints an entity where none holds the
id yet, claims the mapping that says so, and links the canonical tracks. It
runs in the track write's transaction. Every decision is the domain's
(``domain.matching.minting``); the walk only sequences the repository calls.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

from attrs import define

from src.domain.entities import Track
from src.domain.matching.config import MatchingConfig
from src.domain.matching.minting import (
    Identified,
    MintingPlan,
    MintIntake,
    MintSource,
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
    port: MintingPort[Intake, Record, Entity]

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
        track links. Enrichment writes the first two in the same order, so the
        two never hold them crosswise.

        A claim that another transaction won first is refused, and only the
        claim itself can report that. The entity minted for it is deleted, and
        its links go to the holder. One that no track joined is deleted too: a
        track can be on an album by now that its ``canonicals`` entry lacks.
        """
        intake = mint_intake(self.plan, connector, sources, canonicals)
        if not intake.identifiers:
            return MintSummary()

        records = self.port.records
        stored = await records.find_records(connector, intake.identifiers)
        if not stored:
            return MintSummary()
        owners = await records.find_owners_by_record_ids(
            [record.id for record in stored.values()], user_id=user_id
        )
        writes = mint_writes(
            self.plan,
            intake,
            stored,
            owners,
            connector=connector,
            user_id=user_id,
            config=config,
            now=datetime.now(UTC),
        )

        owner_ids = writes.owner_ids
        refused: list[UUID] = []
        if writes.reused:
            await self.port.touch(writes.reused, user_id=user_id)
        if writes.entities:
            _ = await self.port.save(writes.entities)
            held = (await records.claim_mappings(writes.mapping_rows)).held
            if held:
                refused = [
                    owner_id
                    for identifier, owner_id in owner_ids.items()
                    if stored[identifier].id in held
                ]
                await self.port.discard(refused, user_id=user_id)
                owner_ids = {
                    identifier: held.get(stored[identifier].id, owner_id)
                    for identifier, owner_id in owner_ids.items()
                }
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


__all__ = ["Minter"]
