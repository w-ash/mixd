"""Identify canonical artists against MusicBrainz and seed what it knows.

An import mints artists from the ids it already holds; this operation is the
slow half. ``enrichment_run`` owns the loop. This module supplies the artist
recipe: which artists are due, when a hit agrees, and what a window writes.

The run is resumable by design: the artist's own ``updated_at`` is the marker,
moved whether the lookup identified the artist or not, and the candidate query
always hands back the least recently touched rows. A run that is interrupted,
capped by ``limit`` or killed resumes by simply being run again. An artist that
MusicBrainz did not answer for is not marked, so it keeps its place in the queue.

One MusicBrainz response pays for four services. Its ``url-rels`` carry the
artist's Spotify, Discogs, Apple and Tidal ids, so a single lookup seeds
``connector_artists`` rows and id-tier mappings for services Mixd has never
called — which is why the alternative (four name searches) is not on the
table at all.

That seeding is additive and never corrective. An id the user already
resolves keeps the mapping it has — the import path's first-hand ``direct``
outranks an inferred rel — and is merely stamped as seen. When the live
mapping names a different canonical artist, the two disagree about who owns
the id; the mapping still stands, and the disagreement is reported as an
issue for its owner to settle. The MusicBrainz mapping is no exception: two
canonical artists may share an MBID — it is a reference, not a key, and both
keep the identity and the aliases — but only the first may map it.
"""

from collections.abc import Awaitable, Collection, Sequence, Set as AbstractSet
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.enrichment_run import (
    MUSICBRAINZ,
    Identified,
    MappingClaim,
    MatchEvidence,
    Prepared,
    WindowWrites,
    run_enrichment,
)
from src.config import create_matching_config
from src.config.constants import BusinessLimits
from src.domain.entities.artist import Artist, ArtistAlias, ConnectorArtist
from src.domain.entities.operations import OperationResult
from src.domain.entities.progress import ProgressEmitter
from src.domain.entities.resolution_event import EntityKind
from src.domain.entities.track_mapping import MatchMethod
from src.domain.matching.artist_enrichment import (
    ArtistEnrichmentProviderProtocol,
    ArtistLookup,
    ArtistUrlRel,
)
from src.domain.matching.config import MatchingConfig
from src.domain.matching.levelled_confidence import calculate_artist_confidence
from src.domain.matching.text_normalization import normalize_for_comparison
from src.domain.matching.types import ArtistEvidence
from src.domain.repositories.artist import (
    ArtistAliasRepositoryProtocol,
    ArtistConnectorRepositoryProtocol,
    ArtistIdentity,
    ArtistRepositoryProtocol,
)
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class EnrichArtistsCommand:
    """Selectors for one artist-enrichment pass. No ``limit`` means all that is due."""

    user_id: str
    limit: int | None = None
    refresh_older_than_days: int = 30
    dry_run: bool = False


@define(frozen=True, slots=True)
class EnrichArtistsResult:
    """Enrichment outcome.

    Every count rides in ``result.summary_metrics`` — every caller either
    renders that table or forwards the ``OperationResult`` whole.
    """

    result: OperationResult


@define(slots=True)
class EnrichArtistsUseCase:
    """Resolve canonical artists to MusicBrainz and cache what it returns."""

    # Defaults to the unit of work's provider; set only to substitute a
    # source (an integration test's fake), never to pick a different service.
    provider: ArtistEnrichmentProviderProtocol | None = None

    async def execute(
        self,
        command: EnrichArtistsCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> EnrichArtistsResult:
        """Run one enrichment pass over the artists due for it."""
        async with uow:
            recipe = _ArtistRecipe(
                provider=self.provider or uow.get_artist_enrichment_provider(),
                config=create_matching_config(),
                artists=uow.get_artist_repository(),
                connectors=uow.get_artist_connector_repository(),
                aliases=uow.get_artist_alias_repository(),
            )
            result = await run_enrichment(
                recipe,
                uow,
                user_id=command.user_id,
                limit=command.limit,
                older_than=datetime.now(UTC)
                - timedelta(days=command.refresh_older_than_days),
                dry_run=command.dry_run,
                progress_emitter=progress_emitter,
            )
        result.summary_metrics.add(
            "aliases_written", recipe.filled, "Aliases Cached", significance=2
        )
        return EnrichArtistsResult(result=result)


@define(slots=True)
class _ArtistRecipe:
    """The artist half of an enrichment run."""

    kind: ClassVar[EntityKind] = "artist"
    window_size: ClassVar[int] = 25
    shares_mbids: ClassVar[bool] = False

    provider: ArtistEnrichmentProviderProtocol
    config: MatchingConfig
    artists: ArtistRepositoryProtocol
    connectors: ArtistConnectorRepositoryProtocol
    aliases: ArtistAliasRepositoryProtocol
    # Aliases cached.
    filled: int = 0

    def count_due(self, *, user_id: str, older_than: datetime) -> Awaitable[int]:
        return self.artists.count_needing_enrichment(
            user_id=user_id, older_than=older_than
        )

    def candidates(
        self,
        *,
        user_id: str,
        older_than: datetime,
        limit: int,
        excluding: Collection[UUID],
    ) -> Awaitable[Sequence[Artist]]:
        return self.artists.list_needing_enrichment(
            user_id=user_id,
            older_than=older_than,
            limit=limit,
            excluding=excluding,
        )

    def label(self, entity: Artist) -> str:
        return entity.name

    def mbid_of(self, entity: Artist) -> str | None:
        return entity.mbid

    def search(self, entity: Artist) -> Awaitable[Sequence[ArtistLookup]]:
        return self.provider.search_artist(entity.name)

    def lookup(self, mbid: str) -> Awaitable[ArtistLookup | None]:
        return self.provider.lookup_artist(mbid)

    def anchor_evidence(self) -> ArtistEvidence:
        return calculate_artist_confidence("mbid", config=self.config)

    def agree(self, entity: Artist, hit: ArtistLookup) -> ArtistEvidence | None:
        """Evidence when the artist's name is exactly a spelling the hit states.

        Agreement is exact on a normalized spelling — the hit's own name or
        any alias MusicBrainz states for it — never a fuzzy score. A ranked
        near-miss is what makes a name search dangerous: "Aphex Twin Tribute
        Band" contains every token of the name it is not, and no threshold
        over a fuzzy ratio separates that from a real rename.
        """
        target = normalize_for_comparison(entity.name)
        if not target:
            return None
        for index, spelling in enumerate(hit.alias_names()):
            if normalize_for_comparison(spelling) == target:
                return calculate_artist_confidence(
                    # An agreement reached through a stated alias is
                    # identity-grade: "TEED" and the full name are one act, not
                    # two names that look alike.
                    "alias_name" if index else "name",
                    name_similarity=self.config.identical_similarity_score,
                    config=self.config,
                )
        return None

    async def prepare(self, window: Sequence[Artist]) -> Prepared[Artist]:
        """Nothing: one MusicBrainz lookup states all that an artist needs."""
        return Prepared(window)

    def preview(self, identified: Sequence[Identified[Artist, ArtistLookup]]) -> int:
        """Count the aliases and mappings the lookups state."""
        lookups = [found.lookup for found in identified]
        self.filled += sum(len(lookup.alias_names()) for lookup in lookups)
        return sum(1 + len(lookup.url_rels) for lookup in lookups)

    async def write(
        self,
        identified: Sequence[Identified[Artist, ArtistLookup]],
        unresolved: Sequence[UUID],
        *,
        unanswered: AbstractSet[UUID],
        user_id: str,
    ) -> WindowWrites[Artist]:
        """Write connector records, aliases, then the artists themselves.

        The connector records go first: they are the rows two users' runs
        share, and holding a MusicBrainz record's row is what serializes the
        replacement of its aliases. An import locks them before its artists
        too. The artists are locked together before the first of them changes.
        """
        records: dict[tuple[str, str], ConnectorArtist] = {}
        cached = 0
        if identified:
            records = await self._write_records(identified)
            cached = await self._write_aliases(identified, records)

        _ = await self.artists.lock(
            [*(found.entity.id for found in identified), *unresolved], user_id=user_id
        )
        if unresolved:
            await self.mark_visited(unresolved, unanswered=unanswered, user_id=user_id)
        if identified:
            await self.artists.set_identity(
                [
                    ArtistIdentity(
                        artist_id=found.entity.id,
                        mbid=found.lookup.mbid,
                        kind=found.lookup.kind,
                    )
                    for found in identified
                ],
                user_id=user_id,
            )
        return WindowWrites(
            claims=[
                claim for found in identified for claim in self._claims(found, records)
            ],
            filled=cached,
        )

    async def mark_visited(
        self,
        entity_ids: Sequence[UUID],
        *,
        unanswered: AbstractSet[UUID],
        user_id: str,
    ) -> None:
        _ = await self.artists.touch(
            [i for i in entity_ids if i not in unanswered], user_id=user_id
        )

    async def _write_aliases(
        self,
        identified: Sequence[Identified[Artist, ArtistLookup]],
        records: dict[tuple[str, str], ConnectorArtist],
    ) -> int:
        """Replace the aliases of the window's MusicBrainz records, and count them."""
        # Two artists may share an MBID, so aliases are keyed by the record.
        aliases: dict[UUID, list[ArtistAlias]] = {}
        cached = 0
        for found in identified:
            record_id = records[MUSICBRAINZ, found.lookup.mbid].id
            aliases[record_id] = _alias_records(found.lookup, record_id)
            cached += len(aliases[record_id])
        _ = await self.aliases.replace_aliases(
            list(aliases), [alias for rows in aliases.values() for alias in rows]
        )
        return cached

    async def _write_records(
        self, identified: Sequence[Identified[Artist, ArtistLookup]]
    ) -> dict[tuple[str, str], ConnectorArtist]:
        """Store the window's connector records, keyed by service and identifier.

        MusicBrainz' own payload overwrites its row. A rel is insert-or-touch,
        never overwrite: it states an id and a URL, and ``connector_artists``
        is global. Writing this user's canonical name and ``{"url": …}`` over
        the row an import wrote from the service's own payload would degrade
        what every tenant's detail page reads.
        """
        stored = {
            MUSICBRAINZ: await self.connectors.upsert_records(
                MUSICBRAINZ, [_musicbrainz_record(found.lookup) for found in identified]
            )
        }
        # Reversed, so the first artist to name an id describes its new row.
        by_service: dict[str, dict[str, ConnectorArtist]] = {}
        for found in reversed(identified):
            for rel in found.lookup.url_rels:
                by_service.setdefault(rel.service, {})[rel.identifier] = _rel_record(
                    found.entity, rel
                )
        for service in sorted(by_service):
            stored[service] = await self.connectors.ensure_records(
                service, list(by_service[service].values())
            )
        return {
            (service, identifier): record
            for service, records in stored.items()
            for identifier, record in records.items()
        }

    def _claims(
        self,
        found: Identified[Artist, ArtistLookup],
        records: dict[tuple[str, str], ConnectorArtist],
    ) -> list[MappingClaim[Artist]]:
        """The mappings one lookup supports, the MusicBrainz anchor first.

        Several rels for one service are normal (alias projects carry separate
        ids and are linked, never merged), so every one is claimed and the
        election picks which the UI shows.
        """
        id_evidence = calculate_artist_confidence("connector_id", config=self.config)
        anchor = records[MUSICBRAINZ, found.lookup.mbid]
        return [
            _claim(found.entity, anchor, "mbid", found.evidence),
            *(
                _claim(
                    found.entity,
                    records[service, rel.identifier],
                    "mb_url_rel",
                    id_evidence,
                )
                for service, rels in _rels_by_service(found.lookup).items()
                for rel in rels
            ),
        ]


def _claim(
    artist: Artist,
    record: ConnectorArtist,
    match_method: MatchMethod,
    evidence: MatchEvidence,
) -> MappingClaim[Artist]:
    """The claim of one artist on one connector record."""
    return MappingClaim(
        entity=artist,
        service=record.connector_name,
        identifier=record.connector_artist_identifier,
        record_id=record.id,
        match_method=match_method,
        evidence=evidence,
    )


def _musicbrainz_record(lookup: ArtistLookup) -> ConnectorArtist:
    """The ``connector_artists`` row for what MusicBrainz said."""
    return ConnectorArtist(
        connector_name=MUSICBRAINZ,
        connector_artist_identifier=lookup.mbid,
        name=lookup.name,
        raw_metadata={
            "kind": lookup.kind,
            "disambiguation": lookup.disambiguation,
            "aliases": [
                {
                    "name": alias.name,
                    "sort_name": alias.sort_name,
                    "alias_type": alias.alias_type,
                    "locale": alias.locale,
                }
                for alias in lookup.aliases
            ],
            "url_rels": [
                {"service": rel.service, "identifier": rel.identifier, "url": rel.url}
                for rel in lookup.url_rels
            ],
        },
    )


def _alias_records(
    lookup: ArtistLookup, connector_artist_id: UUID
) -> list[ArtistAlias]:
    """Alias rows for one lookup, one per distinct (name, type, locale).

    The primary name is stored as an alias of itself so the equivalence cache
    is complete from this table alone: MusicBrainz moves which spelling is
    primary over time ("TEED" is the primary name now, the long form the
    alias), and a reader must not have to join back to find out.
    """
    rows = [
        ArtistAlias(
            connector_artist_id=connector_artist_id,
            name=lookup.name,
            is_primary=True,
        ),
        *(
            ArtistAlias(
                connector_artist_id=connector_artist_id,
                name=alias.name,
                sort_name=alias.sort_name,
                alias_type=alias.alias_type,
                locale=alias.locale,
            )
            for alias in lookup.aliases
            if alias.name
        ),
    ]
    return list({(row.name, row.alias_type, row.locale): row for row in rows}.values())


def _rel_record(artist: Artist, rel: ArtistUrlRel) -> ConnectorArtist:
    """The ``connector_artists`` row for an id MusicBrainz states second-hand."""
    return ConnectorArtist(
        connector_name=rel.service,
        connector_artist_identifier=rel.identifier,
        name=artist.name,
        raw_metadata={"url": rel.url},
    )


def _rels_by_service(lookup: ArtistLookup) -> dict[str, list[ArtistUrlRel]]:
    """Group the lookup's external ids by the service that issued them."""
    grouped: dict[str, list[ArtistUrlRel]] = {}
    for rel in lookup.url_rels:
        grouped.setdefault(rel.service, []).append(rel)
    return grouped


async def run_enrich_artists(
    *,
    user_id: str,
    limit: int | None = None,
    refresh_older_than_days: int = 30,
    dry_run: bool = False,
    progress_emitter: ProgressEmitter | None = None,
) -> EnrichArtistsResult:
    """Convenience wrapper mirroring ``run_rebuild`` for CLI, API and chat."""
    from src.application.runner import execute_use_case

    command = EnrichArtistsCommand(
        user_id=user_id,
        limit=limit,
        refresh_older_than_days=refresh_older_than_days,
        dry_run=dry_run,
    )
    return await execute_use_case(
        lambda uow: EnrichArtistsUseCase().execute(
            command, uow, progress_emitter=progress_emitter
        ),
        user_id=user_id,
        statement_timeout=BusinessLimits.BULK_IMPORT_STATEMENT_TIMEOUT,
    )
