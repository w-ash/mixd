"""MusicBrainz as the source of album identity.

Adapts :class:`MusicBrainzAPIClient` to
:class:`~src.domain.matching.album_enrichment.AlbumEnrichmentProviderProtocol`.
Pacing and 503 backoff are the client's; nothing here retries.
"""

from attrs import define

from src.domain.matching.album_enrichment import Release, ReleaseGroup
from src.infrastructure.connectors._shared.barcode import normalize_barcode
from src.infrastructure.connectors.musicbrainz.client import MusicBrainzAPIClient
from src.infrastructure.connectors.musicbrainz.conversions import convert_release_group


@define(frozen=True, slots=True)
class MusicBrainzAlbumEnrichmentProvider:
    """MusicBrainz implementation of the album enrichment port."""

    client: MusicBrainzAPIClient

    async def search_release_groups(
        self, title: str, artist: str
    ) -> list[ReleaseGroup]:
        """Candidate release groups, in MusicBrainz relevance order."""
        hits = await self.client.search_release_group(title, artist)
        return [convert_release_group(hit) for hit in hits]

    async def lookup_release_group(self, mbid: str) -> ReleaseGroup | None:
        """One release group, with its pages on other services."""
        group = await self.client.get_release_group(mbid)
        return convert_release_group(group) if group else None

    async def lookup_release(self, mbid: str) -> Release | None:
        """One release, and its group under the title of this edition."""
        release = await self.client.get_release(mbid)
        if release is None or release.release_group is None:
            return None
        return Release(
            mbid=release.id,
            title=release.title,
            barcode=normalize_barcode(release.barcode),
            group=convert_release_group(
                release.release_group, edition_titles=(release.title,)
            ),
        )
