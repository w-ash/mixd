"""Is a credited artist an existing canonical artist, or a new one?

The artist rules for ``plan_resolution``, and the artist half of the shared
minting walk (``domain.matching.minting``): reading the connector credits a
payload carries into the claims the planner decides (``credited_artists``),
and turning its decisions into credit fills (``credit_links``).

Import mints from the ids it already holds and never from a name: a
description is filed only under a connector artist id (``strong_id``) and
``ArtistResolutionRules.same`` refuses every name comparison. The id is the
credit's own ``connector_artist_identifier`` — the connector-track writer
has already stored the ``connector_artists`` record it names. A credit with
no id (Apple's song payload) stays a pending credit.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import override
from uuid import UUID

from attrs import define, field

from src.domain.entities.artist import Artist, ConnectorArtist, is_various_artists
from src.domain.entities.track import ConnectorArtistCredit, Track
from src.domain.matching.canonical_resolution import Described
from src.domain.matching.config import MatchingConfig
from src.domain.matching.levelled_confidence import calculate_artist_confidence
from src.domain.matching.minting import NAME_KEYED_CONNECTORS, ServiceIdRules
from src.domain.matching.text_normalization import normalize_for_comparison
from src.domain.matching.types import ArtistEvidence


@define(frozen=True, slots=True)
class ArtistDescription:
    """An artist as the identity question sees it: a name and, when known, its MBID."""

    name: str
    mbid: str | None = None


def artist_identity_key(description: ArtistDescription) -> str:
    """The name bucket a description would be filed under, normalized."""
    return normalize_for_comparison(description.name)


@define(frozen=True, slots=True)
class ArtistResolutionRules(ServiceIdRules[ArtistDescription, Artist]):
    """The artist rules: a connector artist id decides, a name never does."""

    @override
    def describe(self, entity: Artist) -> ArtistDescription:
        return ArtistDescription(name=entity.name, mbid=entity.mbid)

    @override
    def id_evidence(self) -> ArtistEvidence:
        return calculate_artist_confidence("connector_id", config=self.config)


# ---------------------------------------------------------------------------
# The import-path minter's artist half
# ---------------------------------------------------------------------------


@define(frozen=True, slots=True)
class ArtistCreditSource:
    """One connector payload's credits, keyed by the payload's track identifier.

    Each credit carries the service's own artist id (or ``None``) on itself,
    so nothing here is positional with anything else.
    """

    key: str
    credits: tuple[ConnectorArtistCredit, ...] = field(converter=tuple)


@define(frozen=True, slots=True)
class CreditClaim:
    """A credit that names a connector artist the planner may decide on."""

    key: str
    credited_name: str
    identifier: str


@define(frozen=True, slots=True)
class ArtistIntake:
    """What a batch of payloads claims about artists, before any probe.

    ``claims`` are the credits the planner decides — none for a name-keyed
    connector, none for a credit without an id. The connector-artist rows
    they name were written with the connector tracks; the minter reads them
    back by identifier.
    """

    claims: tuple[CreditClaim, ...]

    @property
    def identifiers(self) -> list[str]:
        """The identifiers the claims name, first sighting first."""
        return list(dict.fromkeys(claim.identifier for claim in self.claims))

    @property
    def names(self) -> dict[str, str]:
        """The credited name per identifier — the first sighting's spelling."""
        names: dict[str, str] = {}
        for claim in self.claims:
            names.setdefault(claim.identifier, claim.credited_name)
        return names

    def described(
        self, stored: Mapping[str, ConnectorArtist]
    ) -> list[Described[str, ArtistDescription]]:
        """One description per claimed identifier, filed under its stored row id.

        ``name_key`` stays ``None``: a name never settles an artist on the
        import path. An identifier with no stored row is not described.
        """
        names = self.names
        return [
            Described(
                key=identifier,
                description=ArtistDescription(name=names[identifier]),
                strong_id=str(stored[identifier].id),
                name_key=None,
            )
            for identifier in self.identifiers
            if identifier in stored
        ]


def credited_artists(
    connector: str, sources: Sequence[ArtistCreditSource]
) -> ArtistIntake:
    """The claims a batch of payloads carries.

    A credit with no id is skipped outright; a Various Artists credit is never
    a claim (the sentinel is a compilation flag, not an artist). A name-keyed
    connector's credits are never claims.
    """
    if connector in NAME_KEYED_CONNECTORS:
        return ArtistIntake(claims=())
    claims: list[CreditClaim] = []
    for source in sources:
        for credit in source.credits:
            identifier = credit.connector_artist_identifier
            if identifier is None or is_various_artists(credit.credited_name):
                continue
            claims.append(
                CreditClaim(
                    key=source.key,
                    credited_name=credit.credited_name,
                    identifier=identifier,
                )
            )
    return ArtistIntake(claims=tuple(claims))


@define(frozen=True, slots=True)
class ArtistMintingPlan:
    """The artist :class:`~src.domain.matching.minting.MintingPlan`."""

    def outstanding(
        self, source: ArtistCreditSource, canonical: Track
    ) -> ArtistCreditSource | None:
        """The source's credits that fill an unlinked credit of the canonical.

        By name, as the credits are filled. A name credited twice stays while
        either credit is unlinked. A name that the canonical does not credit
        is dropped: no track would join the artist minted for it.
        """
        unlinked = {
            normalize_for_comparison(credit.credited_name)
            for credit in canonical.artists
            if credit.artist_id is None
        }
        if not unlinked:
            return None
        return ArtistCreditSource(
            source.key,
            tuple(
                credit
                for credit in source.credits
                if normalize_for_comparison(credit.credited_name) in unlinked
            ),
        )

    def intake(
        self,
        connector: str,
        sources: Sequence[ArtistCreditSource],
        canonicals: Mapping[str, Track],
    ) -> ArtistIntake:
        """The credits that name a connector artist."""
        del canonicals
        return credited_artists(connector, sources)

    def describe(
        self, intake: ArtistIntake, stored: Mapping[str, ConnectorArtist]
    ) -> list[Described[str, ArtistDescription]]:
        """The claimed identifiers that have a stored record."""
        return intake.described(stored)

    def rules(self, config: MatchingConfig) -> ArtistResolutionRules:
        """A connector artist id decides; a name never does."""
        return ArtistResolutionRules(config)

    def create(self, description: ArtistDescription, *, user_id: str) -> Artist:
        """An artist under the name the batch first credits the id with."""
        return Artist(name=description.name, user_id=user_id)

    def mapping_ends(
        self, entity: Artist, record: ConnectorArtist
    ) -> Mapping[str, UUID]:
        """The ``artist_mappings`` columns."""
        return {"artist_id": entity.id, "connector_artist_id": record.id}


def credit_links(
    intake: ArtistIntake,
    canonicals: Mapping[str, Track],
    owner_ids: Mapping[str, UUID],
) -> list[tuple[UUID, int, UUID]]:
    """The ``(track, position, artist)`` fills a batch's claims earn.

    A credit is filled on the canonical track its payload resolved to, by
    credited name and not by payload position: a reused canonical's line-up
    need not be the payload's. Only a credit without an artist is filled. When a
    payload credits several artists with one name, each takes one credit, in
    order. Rows are ordered by track and position, so two batches that fill the
    same credits lock them in one order.
    """
    claimed: defaultdict[tuple[str, str], dict[str, None]] = defaultdict(dict)
    for claim in intake.claims:
        name = normalize_for_comparison(claim.credited_name)
        claimed[claim.key, name][claim.identifier] = None

    links: dict[tuple[UUID, int], UUID] = {}
    for (key, name), identifiers in claimed.items():
        canonical = canonicals.get(key)
        if canonical is None:
            continue
        credits = [
            (position, credit.artist_id)
            for position, credit in enumerate(canonical.artists)
            if normalize_for_comparison(credit.credited_name) == name
        ]
        artist_ids = [owner_ids.get(identifier) for identifier in identifiers]
        if len(artist_ids) == 1:
            artist_ids *= len(credits)
        else:
            settled = {i for _, i in credits if i is not None}.intersection(artist_ids)
            credits = [credit for credit in credits if credit[1] not in settled]
            artist_ids = [i for i in artist_ids if i not in settled]
        for (position, linked), artist_id in zip(credits, artist_ids, strict=False):
            if linked is None and artist_id is not None:
                _ = links.setdefault((canonical.id, position), artist_id)
    return [
        (track_id, position, artist_id)
        for (track_id, position), artist_id in sorted(links.items())
    ]


__all__ = [
    "ArtistCreditSource",
    "ArtistDescription",
    "ArtistIntake",
    "ArtistMintingPlan",
    "ArtistResolutionRules",
    "CreditClaim",
    "artist_identity_key",
    "credit_links",
    "credited_artists",
]
