"""The shape artist enrichment hands the domain, and the port that supplies it.

MusicBrainz is the only source this cycle, but the records here are deliberately
service-neutral: Discogs ``namevariations`` are the obvious second alias surface
and disagree with MusicBrainz about which name is primary, so nothing in this
module ranks one source above another.

It lives under ``matching/`` rather than ``repositories/`` because it is a
provider port, not a persistence port — the caller is a use case,
and what comes back is scored, not stored verbatim.
"""

from collections.abc import Sequence
from typing import Protocol

from attrs import define, field

from src.domain.entities.artist import ArtistKind
from src.domain.matching.batch_answers import BatchAnswers

type ArtistPage = tuple[str, str]
"""A service, and its own id of an artist."""


@define(frozen=True, slots=True)
class ArtistAliasRecord:
    """One alternative name for an artist, as a source states it.

    ``alias_type`` carries the source's own typing (MusicBrainz: "Artist name",
    "Legal name", "Search hint") unnormalized — the cache stores what the
    source said, and the equivalence compiled from these rows treats every
    spelling as equal rank.
    """

    name: str
    sort_name: str | None = None
    alias_type: str | None = None
    locale: str | None = None


@define(frozen=True, slots=True)
class ArtistLookup:
    """One source's full statement about an artist.

    ``mbid`` is an anchor, not a key: an act with two pages is two
    canonical artists here, and both are on its one MBID.
    """

    mbid: str
    name: str
    kind: ArtistKind | None = None
    disambiguation: str | None = None
    aliases: tuple[ArtistAliasRecord, ...] = field(factory=tuple)

    def alias_names(self) -> tuple[str, ...]:
        """Every name this artist is known by, primary name first."""
        return (self.name, *(alias.name for alias in self.aliases if alias.name))


class ArtistEnrichmentProviderProtocol(Protocol):
    """Port for a source of artist identity and aliases. Every question is a batch."""

    async def find_by_page(
        self, pages: Sequence[ArtistPage]
    ) -> BatchAnswers[ArtistPage, Sequence[str]]:
        """The MusicBrainz ids of the artists that each page belongs to.

        A link that has ended is left out: the page can show another act now. A page
        of a service whose artists MusicBrainz does not list is ``unusable``.
        """
        ...

    async def get_artists(
        self, mbids: Sequence[str]
    ) -> BatchAnswers[str, ArtistLookup]:
        """The full record of each artist.

        MusicBrainz can merge an artist into another one. The record that comes
        back then has the newer id, and stands under the id that was asked for.
        """
        ...

    async def search_artists(
        self, names: Sequence[str]
    ) -> BatchAnswers[str, Sequence[ArtistLookup]]:
        """Candidate artists for each name, with aliases.

        A name can get the hits of others too: the caller decides which agree.
        """
        ...
