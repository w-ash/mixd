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

**Resume.** ``artists.enriched_at`` says that MusicBrainz answered, whatever it
found. :func:`~src.domain.matching.batch_answers.is_due` is the rule.

Two of the user's artists may be on one MusicBrainz id: it is a reference, not a
key. Both keep the identity, and only the first maps it.
"""

from collections.abc import Mapping, Sequence
from functools import partial
from typing import Final
from uuid import UUID

from attrs import define, field

from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.due_batches import enrich_in_batches
from src.config import create_evaluation_service, create_matching_config, get_logger
from src.domain.entities.artist import Artist, ArtistAlias, ConnectorArtist
from src.domain.entities.operations import OperationResult
from src.domain.entities.playlist import SPOTIFY_CONNECTOR
from src.domain.entities.progress import ProgressEmitter
from src.domain.matching.artist_enrichment import (
    ArtistEnrichmentProviderProtocol,
    ArtistLookup,
)
from src.domain.matching.config import MatchingConfig
from src.domain.matching.levelled_confidence import calculate_artist_confidence
from src.domain.matching.text_normalization import normalize_for_comparison
from src.domain.matching.types import ArtistEvidence
from src.domain.repositories.artist import ArtistIdentity
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)

_MUSICBRAINZ: Final = "musicbrainz"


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


@define(slots=True)
class _Identities:
    """The artists found, and the ones that nobody answered for."""

    found: dict[UUID, tuple[ArtistLookup, ArtistEvidence]] = field(factory=dict)
    unanswered: set[UUID] = field(factory=set)


@define(slots=True)
class EnrichArtistsUseCase:
    """Identify artists on MusicBrainz and cache their aliases."""

    async def execute(
        self, command: EnrichArtistsCommand, uow: UnitOfWorkProtocol
    ) -> EnrichArtistsResult:
        """Look up one batch of artists."""
        user_id = command.user_id
        async with uow:
            artists = await uow.get_artist_repository().get_artists(
                command.artist_ids, user_id=user_id
            )
            mappings = await uow.get_artist_connector_repository().get_full_mappings(
                command.artist_ids, user_id=user_id
            )
            # No connection is held while MusicBrainz is asked.
            await commit_batch(uow)
            identities = await _identify(
                artists,
                {
                    artist_id: frozenset(
                        mapping.record.connector_artist_identifier
                        for mapping in mapped
                        if mapping.record.connector_name == SPOTIFY_CONNECTOR
                    )
                    for artist_id, mapped in mappings.items()
                },
                uow.get_artist_enrichment_provider(),
            )
            await _write(uow, artists, identities, user_id=user_id)
            await uow.commit()
        return EnrichArtistsResult(
            identified=len(identities.found),
            unanswered=frozenset(identities.unanswered),
        )


async def _identify(
    artists: Sequence[Artist],
    spotify_ids: Mapping[UUID, frozenset[str]],
    provider: ArtistEnrichmentProviderProtocol,
) -> _Identities:
    """Find each artist by its Spotify pages, and then by name."""
    config = create_matching_config()
    identities = _Identities()
    await _identify_by_page(artists, spotify_ids, provider, identities, config)
    left = [artist for artist in artists if artist.id not in identities.found]
    if identities.unanswered:
        # MusicBrainz is out: a search by name would wait as long, for less.
        identities.unanswered.update(artist.id for artist in left)
    elif left:
        await _identify_by_name(left, provider, identities, config)
    return identities


async def _identify_by_page(
    artists: Sequence[Artist],
    spotify_ids: Mapping[UUID, frozenset[str]],
    provider: ArtistEnrichmentProviderProtocol,
    identities: _Identities,
    config: MatchingConfig,
) -> None:
    """Accept the one artist that all of an artist's Spotify pages lead to."""
    pages = {i for artist in artists for i in spotify_ids.get(artist.id, ())}
    if not pages:
        return
    links = await provider.find_by_spotify_id(sorted(pages))
    led_to: dict[UUID, ArtistLookup] = {}
    for artist in artists:
        its_pages = spotify_ids.get(artist.id, frozenset())
        if its_pages & links.unanswered:
            identities.unanswered.add(artist.id)
            continue
        linked = {hit.mbid: hit for i in its_pages for hit in links.found.get(i, ())}
        if len(linked) == 1:
            (led_to[artist.id],) = linked.values()
    if not led_to:
        return
    # A link does not state the aliases.
    full = await provider.get_artists([hit.mbid for hit in led_to.values()])
    for artist_id, hit in led_to.items():
        if hit.mbid in full.unanswered:
            identities.unanswered.add(artist_id)
        else:
            identities.found[artist_id] = (
                full.found.get(hit.mbid, hit),
                calculate_artist_confidence("connector_id", config=config),
            )


async def _identify_by_name(
    artists: Sequence[Artist],
    provider: ArtistEnrichmentProviderProtocol,
    identities: _Identities,
    config: MatchingConfig,
) -> None:
    """Accept the one artist that has an artist's name."""
    evaluation = create_evaluation_service()
    hits = await provider.search_artists([artist.name for artist in artists])
    for artist in artists:
        if artist.name in hits.unanswered:
            identities.unanswered.add(artist.id)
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
            identities.found[artist.id] = agreeing[0]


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
    artists: Sequence[Artist],
    identities: _Identities,
    *,
    user_id: str,
) -> None:
    """Write the MusicBrainz records and aliases, then the artists.

    The records are the rows that two users' batches share, and holding one is
    what serializes the replacement of its aliases. An import locks them before
    its artists too.
    """
    repository = uow.get_artist_repository()
    connectors = uow.get_artist_connector_repository()
    found = identities.found
    lookups = {lookup.mbid: lookup for lookup, _ in found.values()}
    records: Mapping[str, ConnectorArtist] = {}
    if lookups:
        records = await connectors.upsert_records(
            _MUSICBRAINZ, [_record(lookup) for lookup in lookups.values()]
        )
        _ = await uow.get_artist_alias_repository().replace_aliases(
            [record.id for record in records.values()],
            [
                alias
                for mbid, lookup in lookups.items()
                for alias in _aliases(lookup, records[mbid].id)
            ],
        )
    present = await repository.lock([artist.id for artist in artists], user_id=user_id)
    await repository.set_identity(
        [
            ArtistIdentity(artist_id=artist_id, mbid=lookup.mbid, kind=lookup.kind)
            for artist_id, (lookup, _) in found.items()
        ],
        user_id=user_id,
    )
    await repository.mark_enriched(
        [i for i in present if i not in identities.unanswered], user_id=user_id
    )
    claims = [
        {
            "user_id": user_id,
            "artist_id": artist_id,
            "connector_artist_id": records[lookup.mbid].id,
            "connector_name": _MUSICBRAINZ,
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
        connector_name=_MUSICBRAINZ,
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
