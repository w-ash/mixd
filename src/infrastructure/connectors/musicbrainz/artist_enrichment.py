"""MusicBrainz as the source of artist identity, asked in batches.

Adapts :class:`MusicBrainzAPIClient` to
:class:`~src.domain.matching.artist_enrichment.ArtistEnrichmentProviderProtocol`.
A service's artist page is the best question: editors link nearly every artist to
its Spotify page (228 of 300 in a sample of 2026-12-24), and it is an id where a name
is not. Each connector declares the address that MusicBrainz lists its artists under.

Pacing, 503 backoff and the outage error are the client's.
"""

from collections.abc import Mapping, Sequence
from itertools import batched
import re
from typing import Final

from attrs import define

from src.domain.entities.artist import ArtistKind
from src.domain.matching.artist_enrichment import (
    ArtistAliasRecord,
    ArtistLookup,
    ArtistPage,
)
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.connectors._shared.external_urls import (
    connector_artist_address,
)
from src.infrastructure.connectors.musicbrainz.batches import (
    IDS_PER_REQUEST,
    NAMES_PER_REQUEST,
    any_of,
    ask_in_batches,
)
from src.infrastructure.connectors.musicbrainz.client import (
    MusicBrainzAPIClient,
    phrase,
    wildcard,
)
from src.infrastructure.connectors.musicbrainz.models import (
    MusicBrainzAlias,
    MusicBrainzArtist,
)

# MusicBrainz takes 100, but 100 encoded addresses are about 7.4 KB, and a
# request line may have 8 KB.
_PAGES_PER_REQUEST: Final = 50

# Each of them can be at an address for each of several countries.
_SEARCHED_PER_REQUEST: Final = 25

# MusicBrainz ``type`` → the three buckets an artist page acts on. An
# orchestra or a choir is a group of people, so both read as "group"; every
# other value MusicBrainz uses ("Character", "Other") reads as "other".
_ARTIST_KINDS: Final[Mapping[str, ArtistKind]] = {
    "person": "person",
    "group": "group",
    "orchestra": "group",
    "choir": "group",
}


def artist_kind_of(mb_type: str | None) -> ArtistKind | None:
    """Map a MusicBrainz artist ``type`` to the domain vocabulary."""
    if not mb_type:
        return None
    return _ARTIST_KINDS.get(mb_type.strip().lower(), "other")


def _alias_record(alias: MusicBrainzAlias) -> ArtistAliasRecord:
    return ArtistAliasRecord(
        name=alias.name,
        sort_name=alias.sort_name,
        alias_type=alias.type,
        locale=alias.locale,
    )


def to_artist_lookup(artist: MusicBrainzArtist) -> ArtistLookup:
    """Convert a validated MusicBrainz artist into the domain record."""
    return ArtistLookup(
        mbid=artist.id,
        name=artist.name,
        kind=artist_kind_of(artist.type),
        disambiguation=artist.disambiguation or None,
        aliases=tuple(_alias_record(alias) for alias in artist.aliases if alias.name),
    )


@define(frozen=True, slots=True)
class MusicBrainzArtistEnrichmentProvider:
    """MusicBrainz implementation of the artist enrichment port."""

    client: MusicBrainzAPIClient

    async def find_by_page(
        self, pages: Sequence[ArtistPage]
    ) -> BatchAnswers[ArtistPage, Sequence[str]]:
        """The artists that editors linked to each service's artist page.

        A link that has ended is left out: the page can show another act now. A page
        of a service that MusicBrainz lists under no address is ``unusable``.
        """
        addresses = {
            page: address
            for page in pages
            if (address := connector_artist_address(*page)) is not None
        }
        exact = [page for page, address in addresses.items() if "*" not in address]
        searched = [page for page, address in addresses.items() if "*" in address]

        async def ask(batch: Sequence[ArtistPage]) -> dict[ArtistPage, Sequence[str]]:
            return await self._linked_to({addresses[page]: page for page in batch})

        async def search(
            batch: Sequence[ArtistPage],
        ) -> dict[ArtistPage, Sequence[str]]:
            hits = await self.client.search_pages(
                " OR ".join(wildcard("url", addresses[page]) for page in batch)
            )
            shapes = {
                page: re.compile(
                    "[^/]+".join(map(re.escape, addresses[page].split("*")))
                )
                for page in batch
            }
            return await self._linked_to({
                hit.resource: page
                for hit in hits
                for page, shape in shapes.items()
                if shape.fullmatch(hit.resource)
            })

        found = await ask_in_batches(exact, _PAGES_PER_REQUEST, ask)
        by_search = (
            BatchAnswers[ArtistPage, Sequence[str]](unanswered=frozenset(searched))
            if found.unanswered
            else await ask_in_batches(searched, _SEARCHED_PER_REQUEST, search)
        )
        return BatchAnswers(
            {**found.found, **by_search.found},
            found.unanswered | by_search.unanswered,
            frozenset(pages) - addresses.keys(),
        )

    async def _linked_to(
        self, page_at: Mapping[str, ArtistPage]
    ) -> dict[ArtistPage, Sequence[str]]:
        """The artists linked to each page, which can be at several addresses."""
        linked: dict[ArtistPage, dict[str, None]] = {}
        for batch in batched(page_at, _PAGES_PER_REQUEST, strict=False):
            for listed in await self.client.get_pages(batch):
                if (page := page_at.get(listed.resource)) is None:
                    continue
                artists = linked.setdefault(page, {})
                for relation in listed.relations:
                    if relation.artist and not relation.ended:
                        artists[relation.artist.id] = None
        return {page: list(artists) for page, artists in linked.items()}

    async def get_artists(
        self, mbids: Sequence[str]
    ) -> BatchAnswers[str, ArtistLookup]:
        """Each artist, with its aliases.

        A hit can be what a lost id was merged into, also when the batch asks for
        the hit's own id. So the lost ones are asked for again without the others,
        and one by one when several were merged.
        """

        async def ask(batch: Sequence[str]) -> dict[str, ArtistLookup]:
            hits = await self.client.search_artists(any_of("arid", batch))
            found = {hit.id: to_artist_lookup(hit) for hit in hits}
            lost = [mbid for mbid in batch if mbid not in found]
            newer = [lookup for mbid, lookup in found.items() if mbid not in batch]
            if len(newer) == 1 and len(lost) == 1:
                found[lost[0]] = newer[0]
            elif found and lost and len(batch) > 1:
                all_lost = len(lost) == len(batch)
                for again in [[mbid] for mbid in lost] if all_lost else [lost]:
                    found |= await ask(again)
            return {mbid: found[mbid] for mbid in batch if mbid in found}

        return await ask_in_batches(mbids, IDS_PER_REQUEST, ask)

    async def search_artists(
        self, names: Sequence[str]
    ) -> BatchAnswers[str, Sequence[ArtistLookup]]:
        """The hits of the search that each name was part of.

        The aliases are searched too: "STRFKR" is one, and no artist's name.
        """

        async def ask(batch: Sequence[str]) -> dict[str, Sequence[ArtistLookup]]:
            hits = await self.client.search_artists(
                " OR ".join(
                    f"{phrase('artist', name)} OR {phrase('alias', name)}"
                    for name in batch
                ),
                one_question=len(batch) == 1,
            )
            artists = [to_artist_lookup(hit) for hit in hits]
            return dict.fromkeys(batch, artists)

        return await ask_in_batches(names, NAMES_PER_REQUEST, ask)
