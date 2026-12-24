"""MusicBrainz as the source of album identity, asked in batches.

Adapts :class:`MusicBrainzAPIClient` to
:class:`~src.domain.matching.album_enrichment.AlbumEnrichmentProviderProtocol`.
Pacing, 503 backoff and the outage error are the client's.
"""

from collections.abc import Sequence
from typing import Final

from attrs import define

from src.domain.matching.album_enrichment import AlbumQuery, ReleaseGroup
from src.domain.matching.batch_answers import BatchAnswers
from src.infrastructure.connectors._shared.barcode import normalize_barcode
from src.infrastructure.connectors.musicbrainz.batches import any_of, ask_in_batches
from src.infrastructure.connectors.musicbrainz.client import (
    MusicBrainzAPIClient,
    escape_lucene,
)
from src.infrastructure.connectors.musicbrainz.conversions import convert_release_group

# How many ids, or names, one search asks about. A name brings more hits.
_IDS_PER_SEARCH: Final = 100
_NAMES_PER_SEARCH: Final = 10


@define(frozen=True, slots=True)
class MusicBrainzAlbumEnrichmentProvider:
    """MusicBrainz implementation of the album enrichment port."""

    client: MusicBrainzAPIClient

    async def find_by_barcode(
        self, barcodes: Sequence[str]
    ) -> BatchAnswers[str, Sequence[ReleaseGroup]]:
        """The groups of the releases that have each barcode, best hit first."""

        async def ask(batch: Sequence[str]) -> dict[str, list[ReleaseGroup]]:
            groups: dict[str, list[ReleaseGroup]] = {}
            for release in await self.client.search_releases(any_of("barcode", batch)):
                barcode = normalize_barcode(release.barcode)
                if barcode and release.release_group:
                    groups.setdefault(barcode, []).append(
                        convert_release_group(release.release_group, edition=release)
                    )
            return groups

        return await ask_in_batches(barcodes, _IDS_PER_SEARCH, ask)

    async def get_release_groups(
        self, mbids: Sequence[str]
    ) -> BatchAnswers[str, ReleaseGroup]:
        """Each release group, with its first release date."""

        async def ask(batch: Sequence[str]) -> dict[str, ReleaseGroup]:
            hits = await self.client.search_release_groups(any_of("rgid", batch))
            return {hit.id: convert_release_group(hit) for hit in hits}

        return await ask_in_batches(mbids, _IDS_PER_SEARCH, ask)

    async def search_release_groups(
        self, queries: Sequence[AlbumQuery]
    ) -> BatchAnswers[AlbumQuery, Sequence[ReleaseGroup]]:
        """The hits of the search that each query was part of."""

        async def ask(
            batch: Sequence[AlbumQuery],
        ) -> dict[AlbumQuery, Sequence[ReleaseGroup]]:
            hits = await self.client.search_release_groups(
                " OR ".join(
                    f'(releasegroup:"{escape_lucene(query.title)}"'
                    f' AND artist:"{escape_lucene(query.artist)}")'
                    for query in batch
                )
            )
            groups = [convert_release_group(hit) for hit in hits]
            return dict.fromkeys(batch, groups)

        return await ask_in_batches(queries, _NAMES_PER_SEARCH, ask)
