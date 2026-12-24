"""Identify a batch of artists on MusicBrainz, and store what it knows of them.

An import mints an artist from the id that a service gave it. MusicBrainz adds
what kind of artist it is and the other names it goes by, which the matcher
compares. That is fetched when somebody opens a page that shows the artist
(``detail_fetch``), or for the whole library from the CLI. One artist is a batch
of one.

**Evidence.** Editors link an artist to its Spotify page, and the import stored
that id: when all the artist's Spotify pages lead to one MusicBrainz artist, it
is that one. An artist without such a link is searched by name. Then exactly one
hit may have the name, as its own or as an alias: Justice, Jungle and Tourist
are several artists each, and a tie identifies nothing.

An artist that has a MusicBrainz id is read by it and keeps it. What one step
found is committed before the next one asks, and no connection is held meanwhile.

**Resume.** ``artists.enriched_at`` says that MusicBrainz answered, whatever it
found. :func:`~src.domain.matching.batch_answers.is_due` is the rule.

Two of the user's artists may be on one MusicBrainz id: it is a reference, not a
key. Both keep the identity, and only the first maps it.
"""

from collections.abc import Mapping, Sequence
from functools import partial
from uuid import UUID

from attrs import define, field

from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.due_batches import enrich_in_batches
from src.config import create_evaluation_service, create_matching_config, get_logger
from src.domain.entities.artist import Artist, ArtistAlias, ConnectorArtist
from src.domain.entities.operations import OperationResult
from src.domain.entities.playlist import MUSICBRAINZ_CONNECTOR, SPOTIFY_CONNECTOR
from src.domain.entities.progress import ProgressEmitter
from src.domain.matching.artist_enrichment import (
    ArtistEnrichmentProviderProtocol,
    ArtistLookup,
)
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.matching.config import MatchingConfig
from src.domain.matching.levelled_confidence import calculate_artist_confidence
from src.domain.matching.text_normalization import normalize_for_comparison
from src.domain.matching.types import ArtistEvidence
from src.domain.repositories.artist import ArtistIdentity
from src.domain.repositories.connector_record import MappedRecord
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class EnrichArtistsCommand:
    """The artists to look up."""

    user_id: str
    artist_ids: tuple[UUID, ...] = field(converter=tuple)


@define(frozen=True, slots=True)
class EnrichArtistsResult:
    """What MusicBrainz gave for one batch.

    ``unanswered`` are the artists that it did not answer for.
    """

    identified: int
    unanswered: frozenset[UUID]


# What MusicBrainz says each artist is, and why they match.
type _Identities = BatchAnswers[UUID, tuple[ArtistLookup, ArtistEvidence]]


@define(slots=True)
class EnrichArtistsUseCase:
    """Identify artists on MusicBrainz and cache their aliases."""

    async def execute(
        self, command: EnrichArtistsCommand, uow: UnitOfWorkProtocol
    ) -> EnrichArtistsResult:
        """Look up one batch of artists."""
        user_id = command.user_id
        async with uow:
            artists = await uow.get_artist_repository().get_owned(
                command.artist_ids, user_id=user_id
            )
            mappings = await uow.get_artist_connector_repository().get_full_mappings(
                command.artist_ids, user_id=user_id
            )
            await commit_batch(uow)

            provider = uow.get_artist_enrichment_provider()
            config = create_matching_config()
            by_id = await _identify_by_id(
                artists, _spotify_ids(mappings), provider, config
            )
            await _write(uow, list(by_id.found), by_id.found, user_id=user_id)
            await commit_batch(uow)

            # An artist whose page got no answer waits for that better evidence.
            settled = by_id.found.keys() | by_id.unanswered
            by_name = await _identify_by_name(
                [a for a in artists if a.mbid is None and a.id not in settled],
                provider,
                config,
            )
            unanswered = by_id.unanswered | by_name.unanswered
            await _write(
                uow,
                [
                    a.id
                    for a in artists
                    if a.id not in by_id.found and a.id not in unanswered
                ],
                by_name.found,
                user_id=user_id,
            )
            await uow.commit()
        return EnrichArtistsResult(
            identified=len(by_id.found) + len(by_name.found),
            unanswered=frozenset(unanswered),
        )


def _spotify_ids(
    mappings: Mapping[UUID, Sequence[MappedRecord[ConnectorArtist]]],
) -> dict[UUID, frozenset[str]]:
    """The Spotify pages of each artist that has one."""
    pages = {
        artist_id: frozenset(
            mapping.record.connector_artist_identifier
            for mapping in mapped
            if mapping.record.connector_name == SPOTIFY_CONNECTOR
        )
        for artist_id, mapped in mappings.items()
    }
    return {artist_id: ids for artist_id, ids in pages.items() if ids}


async def _identify_by_id(
    artists: Sequence[Artist],
    spotify_ids: Mapping[UUID, frozenset[str]],
    provider: ArtistEnrichmentProviderProtocol,
    config: MatchingConfig,
) -> _Identities:
    """Read each artist by the MusicBrainz id it has, or that its pages lead to."""
    found: dict[UUID, tuple[ArtistLookup, ArtistEvidence]] = {}
    unanswered: set[UUID] = set()
    led_to = {artist.id: artist.mbid for artist in artists if artist.mbid is not None}
    has_id = frozenset(led_to)
    pages = {i: ids for i, ids in spotify_ids.items() if i not in has_id}
    if pages:
        links = await provider.find_by_spotify_id(
            sorted(frozenset[str]().union(*pages.values()))
        )
        for artist_id, its_pages in pages.items():
            if its_pages & links.unanswered:
                unanswered.add(artist_id)
                continue
            # One artist that all of its pages lead to, or none.
            linked = {mbid for i in its_pages for mbid in links.found.get(i, ())}
            if len(linked) == 1:
                (led_to[artist_id],) = linked
    if not led_to:
        return BatchAnswers(found, frozenset(unanswered))
    known = await provider.get_artists(list(led_to.values()))
    for artist_id, mbid in led_to.items():
        if (lookup := known.found.get(mbid)) is not None:
            level = "mbid" if artist_id in has_id else "connector_id"
            found[artist_id] = (
                lookup,
                calculate_artist_confidence(level, config=config),
            )
        elif mbid in known.unanswered or artist_id not in has_id:
            # Also when the search does not have a linked artist yet.
            unanswered.add(artist_id)
    return BatchAnswers(found, frozenset(unanswered))


async def _identify_by_name(
    artists: Sequence[Artist],
    provider: ArtistEnrichmentProviderProtocol,
    config: MatchingConfig,
) -> _Identities:
    """Accept the one artist that has an artist's name."""
    found: dict[UUID, tuple[ArtistLookup, ArtistEvidence]] = {}
    unanswered: set[UUID] = set()
    if not artists:
        return BatchAnswers(found, frozenset(unanswered))
    evaluation = create_evaluation_service()
    hits = await provider.search_artists([artist.name for artist in artists])
    for artist in artists:
        if artist.name in hits.unanswered:
            unanswered.add(artist.id)
            continue
        agreeing = [
            (hit, evidence)
            for hit in hits.found.get(artist.name, ())
            if (evidence := _agreement(artist, hit, config)) is not None
        ]
        if len(agreeing) > 1:
            logger.info(
                "Artist left unidentified: several have the name",
                name=artist.name,
                mbids=[hit.mbid for hit, _ in agreeing],
            )
        elif agreeing and evaluation.should_accept_match(agreeing[0][1].final_score):
            found[artist.id] = agreeing[0]
    return BatchAnswers(found, frozenset(unanswered))


def _agreement(
    artist: Artist, hit: ArtistLookup, config: MatchingConfig
) -> ArtistEvidence | None:
    """Evidence when the artist's name is exactly a spelling that the hit states.

    Never a fuzzy score: "Aphex Twin Tribute Band" contains every token of the
    name it is not, and no threshold tells that from a real rename.
    """
    target = normalize_for_comparison(artist.name)
    if not target:
        return None
    for index, spelling in enumerate(hit.alias_names()):
        if normalize_for_comparison(spelling) == target:
            return calculate_artist_confidence(
                # A stated alias is identity-grade: "TEED" and the full name are
                # one act, not two names that look alike.
                "alias_name" if index else "name",
                name_similarity=config.identical_similarity_score,
                config=config,
            )
    return None


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


async def _write(
    uow: UnitOfWorkProtocol,
    answered: Sequence[UUID],
    found: Mapping[UUID, tuple[ArtistLookup, ArtistEvidence]],
    *,
    user_id: str,
) -> None:
    """Write the MusicBrainz records and aliases, then the artists.

    ``answered`` are the artists to mark as looked up: the found, and the ones
    that MusicBrainz does not know.

    The records are the rows that two users' batches share, and holding one is
    what serializes the replacement of its aliases. An import locks them before
    its artists too.
    """
    if not answered:
        return
    repository = uow.get_artist_repository()
    connectors = uow.get_artist_connector_repository()
    lookups = {lookup.mbid: lookup for lookup, _ in found.values()}
    records: Mapping[str, ConnectorArtist] = {}
    if lookups:
        records = await connectors.upsert_records(
            MUSICBRAINZ_CONNECTOR, [_record(lookup) for lookup in lookups.values()]
        )
        _ = await uow.get_artist_alias_repository().replace_aliases(
            [record.id for record in records.values()],
            [
                alias
                for mbid, lookup in lookups.items()
                for alias in _aliases(lookup, records[mbid].id)
            ],
        )
    present = await repository.lock(answered, user_id=user_id)
    await repository.set_identity(
        [
            ArtistIdentity(artist_id=artist_id, mbid=lookup.mbid, kind=lookup.kind)
            for artist_id, (lookup, _) in found.items()
        ],
        user_id=user_id,
    )
    await repository.mark_enriched(list(present), user_id=user_id)
    claims = [
        {
            "user_id": user_id,
            "artist_id": artist_id,
            "connector_artist_id": records[lookup.mbid].id,
            "connector_name": MUSICBRAINZ_CONNECTOR,
            "match_method": "mbid",
            "confidence": evidence.final_score,
            "confidence_evidence": evidence.as_dict(),
        }
        for artist_id, (lookup, evidence) in found.items()
        if artist_id in present
    ]
    if claims:
        _ = await connectors.claim_mappings(claims)


def _record(lookup: ArtistLookup) -> ConnectorArtist:
    """The ``connector_artists`` row for what MusicBrainz said."""
    return ConnectorArtist(
        connector_name=MUSICBRAINZ_CONNECTOR,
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
        },
    )


def _aliases(lookup: ArtistLookup, connector_artist_id: UUID) -> list[ArtistAlias]:
    """Alias rows for one artist, one for each distinct (name, type, locale).

    Its own name is stored as an alias of itself, so that the equivalence cache
    is complete from this table alone: MusicBrainz moves which spelling is the
    primary one over time.
    """
    rows = [
        ArtistAlias(
            connector_artist_id=connector_artist_id, name=lookup.name, is_primary=True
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


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


async def run_enrich_artists(
    artist_ids: Sequence[UUID], *, user_id: str
) -> EnrichArtistsResult:
    """Look up a batch of artists via ``execute_use_case``."""
    from src.application.runner import execute_use_case

    command = EnrichArtistsCommand(user_id=user_id, artist_ids=tuple(artist_ids))
    return await execute_use_case(
        lambda uow: EnrichArtistsUseCase().execute(command, uow), user_id=user_id
    )


async def run_enrich_due_artists(
    *,
    user_id: str,
    limit: int | None = None,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Look up every library artist that is due, or ``limit`` of them."""
    from src.application.runner import execute_use_case

    due = await execute_use_case(
        lambda uow: uow.get_artist_repository().list_due_ids(
            user_id=user_id, limit=limit
        ),
        user_id=user_id,
    )
    return await enrich_in_batches(
        "artist",
        due,
        partial(run_enrich_artists, user_id=user_id),
        progress_emitter=progress_emitter,
    )
