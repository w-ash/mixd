"""The pure half of the import-path minting walk, shared by every typed entity.

An import mints canonical artists (and albums) from the service ids its
payloads carry. What a batch claims, and the rows its decisions persist, are
decided here; a :class:`MintingPlan` states what is specific to one entity.
The repository calls between the two are the walk's
(``persistence/repositories/_shared/minting.py``).
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from datetime import datetime
from operator import itemgetter
from typing import Final, Protocol
from uuid import UUID

from attrs import Factory, define, field

from src.domain.entities.track import Track
from src.domain.matching.canonical_resolution import (
    Described,
    ResolutionEvidence,
    ResolutionRules,
    creation_of,
    plan_resolution,
)
from src.domain.matching.config import MatchingConfig
from src.domain.matching.evaluation_service import MatchEvaluationService
from src.domain.matching.types import AlbumEvidence, ArtistEvidence

# Connectors whose artist and album identifiers are the name string itself.
# Their records are stored, but nothing is minted from them: one Last.fm page
# serves every same-name artist, so a name is capped evidence, never identity.
NAME_KEYED_CONNECTORS: Final[frozenset[str]] = frozenset({"lastfm"})


class MintSource(Protocol):
    """One connector payload's claims, keyed by the payload's identifier."""

    @property
    def key(self) -> str:
        """The key ``canonicals`` files this payload's track under."""
        ...


class MintIntake(Protocol):
    """What a batch of sources claims, before any probe."""

    @property
    def identifiers(self) -> Sequence[str]:
        """The connector identifiers the claims name, first sighting first."""
        ...


class Identified(Protocol):
    """A canonical entity or a connector record: anything with a row id."""

    @property
    def id(self) -> UUID:
        """The row id."""
        ...


class MintingPlan[Source, Intake, Record, Desc, Entity](Protocol):
    """What minting one kind of entity decides. Pure."""

    def outstanding(self, source: Source, canonical: Track) -> Source | None:
        """The part of a source its canonical still lacks; None when it lacks nothing."""
        ...

    def intake(
        self,
        connector: str,
        sources: Sequence[Source],
        canonicals: Mapping[str, Track],
    ) -> Intake:
        """The claims the sources make; none for a connector without service ids.

        ``canonicals`` holds the track that each source resolved to.
        """
        ...

    def describe(
        self, intake: Intake, stored: Mapping[str, Record]
    ) -> Sequence[Described[str, Desc]]:
        """One description per claimed identifier that has a stored record.

        Keyed by the identifier, with the record's row id as the strong id and
        no name key: a name never settles an entity on the import path.
        """
        ...

    def rules(self, config: MatchingConfig) -> ResolutionRules[Desc, Entity]:
        """The resolution rules, priced by ``config``."""
        ...

    def create(self, description: Desc, record: Record, *, user_id: str) -> Entity:
        """The new canonical an unowned connector record becomes."""
        ...

    def mapping_ends(self, entity: Entity, record: Record) -> Mapping[str, UUID]:
        """The mapping row's two entity-specific columns."""
        ...


def _service_id_price[Desc, Entity](
    rules: ServiceIdRules[Desc, Entity],
) -> ResolutionEvidence:
    evidence = rules.id_evidence()
    confidence = evidence.final_score
    return ResolutionEvidence(
        method="direct",
        confidence=confidence,
        zone=MatchEvaluationService(rules.config).zone_of(confidence, "direct"),
        match_weight=evidence.match_weight,
        evidence=evidence.as_dict(),
    )


@define(frozen=True, slots=True)
class ServiceIdRules[Desc, Entity](ABC):
    """The import path's resolution rules: a service's own id is the strong id.

    One id is one entity by construction, so a collision on it is never
    suspect, and a creation vouches for itself at the same price. A name never
    matches here. Matching by name is the enrichment operation's job.
    """

    config: MatchingConfig
    _price: ResolutionEvidence = field(
        init=False, default=Factory(_service_id_price, takes_self=True)
    )

    @abstractmethod
    def describe(self, entity: Entity) -> Desc:
        """An existing entity, as the identity question sees it."""

    @abstractmethod
    def id_evidence(self) -> ArtistEvidence | AlbumEvidence:
        """The evidence that a service's own id gives."""

    def strong_match(
        self, description: Desc, owner: Desc
    ) -> tuple[ResolutionEvidence, bool]:
        """The id decided it: neither description bears on the price."""
        del description, owner
        return self._price, False

    def same(self, description: Desc, candidate: Desc) -> ResolutionEvidence | None:
        """Names are never compared."""
        del description, candidate
        return None

    def creation(self, description: Desc) -> ResolutionEvidence:
        """The price of the id that the new entity takes."""
        del description
        return self._price


def mint_intake[Source: MintSource, Intake, Record, Desc, Entity](
    plan: MintingPlan[Source, Intake, Record, Desc, Entity],
    connector: str,
    sources: Sequence[Source],
    canonicals: Mapping[str, Track],
) -> Intake:
    """What a batch claims that its canonicals still lack.

    An intake with no identifiers means the batch needs no pass at all. What a
    canonical already has is never claimed: an entity minted for it would be
    one that no track points at.
    """
    return plan.intake(
        connector,
        [
            outstanding
            for source in sources
            if (canonical := canonicals.get(source.key)) is not None
            and (outstanding := plan.outstanding(source, canonical)) is not None
        ],
        canonicals,
    )


@define(frozen=True, slots=True)
class MintWrites[Entity]:
    """The rows a decided batch persists before its tracks are linked.

    Only creations claim a mapping: a reused entity was found *through* its
    live mapping. ``reused`` names those entities for the freshness touch.
    ``owner_ids`` answers every decided identifier, created or reused.
    """

    entities: tuple[Entity, ...]
    mapping_rows: tuple[Mapping[str, object], ...]
    owner_ids: Mapping[str, UUID]
    reused: tuple[UUID, ...]


def mint_writes[Source, Intake, Record: Identified, Desc, Entity: Identified](
    plan: MintingPlan[Source, Intake, Record, Desc, Entity],
    intake: Intake,
    stored: Mapping[str, Record],
    owners: Mapping[UUID, Entity],
    *,
    connector: str,
    user_id: str,
    config: MatchingConfig,
    now: datetime,
) -> MintWrites[Entity]:
    """Decide every described identifier and state the rows that persist it.

    ``owners`` is keyed by record row id. Mapping rows are ordered by record
    row id, so two batches that claim the same records lock them in one order.
    """
    described = plan.describe(intake, stored)
    outcomes = plan_resolution(
        described,
        strong_owners={str(row_id): owner for row_id, owner in owners.items()},
        name_owners={},
        rules=plan.rules(config),
    )
    owner_ids: dict[str, UUID] = {}
    entities: list[Entity] = []
    reused: dict[UUID, None] = {}
    claims: list[tuple[UUID, Mapping[str, object]]] = []
    for item in described:
        identifier = item.key
        outcome = outcomes[identifier]
        if outcome.kind == "reuse":
            if outcome.canonical is None:
                raise ValueError("record row ids are unique, so none has a leader")
            owner_ids[identifier] = outcome.canonical.id
            reused[outcome.canonical.id] = None
            continue
        create = creation_of(outcome)
        if create is None:  # pragma: no cover - every non-reuse outcome creates
            raise ValueError("an outcome that is not a reuse creates")
        record = stored[identifier]
        entity = plan.create(item.description, record, user_id=user_id)
        owner_ids[identifier] = entity.id
        entities.append(entity)
        claims.append((
            record.id,
            {
                "user_id": user_id,
                **plan.mapping_ends(entity, record),
                "connector_name": connector,
                "match_method": create.evidence.method,
                "confidence": create.evidence.confidence,
                "confidence_evidence": create.evidence.evidence,
                "origin": "automatic",
                "last_seen_at": now,
            },
        ))
    return MintWrites(
        entities=tuple(entities),
        mapping_rows=tuple(row for _, row in sorted(claims, key=itemgetter(0))),
        owner_ids=owner_ids,
        reused=tuple(reused),
    )


__all__ = [
    "NAME_KEYED_CONNECTORS",
    "Identified",
    "MintIntake",
    "MintSource",
    "MintWrites",
    "MintingPlan",
    "ServiceIdRules",
    "mint_intake",
    "mint_writes",
]
