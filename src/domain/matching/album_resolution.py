"""Which album a title or an id names, and when an import mints one.

**Titles.** An edition is the same album on another pressing: a remaster, a
deluxe or anniversary edition, a mono mix. A re-recording, a concert, or a
remix album is a different work. The rule errs toward two albums: a wrong split
can be joined later by its release group, and a wrong merge cannot be undone.

Migration 068 carries a frozen SQL copy of :func:`strip_edition_qualifiers` in
``persistence/database/backfills.py``;
``tests/integration/repositories/test_album_backfill.py`` pins the two to each
other.

**Ids.** An import mints an album from the service's own album id and never
from a title, so two editions become two albums.

**MusicBrainz.** A release group is an album's only when the title without its
edition and the primary credit are both equal. No identity is better than a
wrong one.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
import re
from typing import Final, override
from uuid import UUID

from attrs import define, field

from src.domain.entities.album import Album, ConnectorAlbum, ConnectorAlbumPlacement
from src.domain.entities.artist import is_various_artists
from src.domain.entities.track import ArtistCredit, ConnectorArtistCredit, Track
from src.domain.matching.album_enrichment import ReleaseGroup
from src.domain.matching.canonical_resolution import Described
from src.domain.matching.config import MatchingConfig
from src.domain.matching.levelled_confidence import calculate_album_confidence
from src.domain.matching.minting import NAME_KEYED_CONNECTORS, ServiceIdRules
from src.domain.matching.text_normalization import normalize_for_comparison
from src.domain.matching.types import AlbumEvidence

_COLLECTORS: Final = r"collector\W?s"
# The words that say "edition" alone.
_EDITION_WORD: Final = (
    r"re-?master(?:s|ed|ing)?|deluxe|expanded|anniversary|bonus|re-?issued?|mono|stereo"
)
# The words that may stand beside them. Any other word ("live", "Taylor's")
# makes the qualifier part of the title.
_BESIDE_EDITION: Final = (
    r"\d+(?:st|nd|rd|th)?|the|and|with|original|super|special|limited|legacy|"
    rf"definitive|{_COLLECTORS}|editions?|versions?|album|recordings?|"
    r"digital(?:ly)?|newly|tracks?|mix|master"
)
_GAP: Final = r"[\s,/&+:-]"
# A run of allowed words. Titles come from outside, so a run is read in one
# pass: each word has one reading, and the possessive ``*+`` never tries another.
_WORD: Final = rf"(?:{_EDITION_WORD}|{_BESIDE_EDITION})"
_RUN: Final = rf"\s*({_WORD}(?:{_GAP}++{_WORD})*+)\s*"
_BRACKETED_RUN: Final = re.compile(rf"\s*[(\[]{_RUN}[)\]]", re.IGNORECASE)
_DASH: Final = re.compile(r"\s[-\u2013\u2014]")
_DASHED_RUN: Final = re.compile(_RUN, re.IGNORECASE)
# What makes a run a qualifier: an edition word, or a kind of edition.
_NAMES_AN_EDITION: Final = re.compile(
    rf"(?:^|(?<={_GAP}))"
    rf"(?:{_EDITION_WORD}|(?:special|limited|legacy|definitive|{_COLLECTORS})\s+editions?)"
    rf"(?:$|(?={_GAP}))",
    re.IGNORECASE,
)


def _without_bracketed_qualifier(match: re.Match[str]) -> str:
    return "" if _NAMES_AN_EDITION.search(match[1]) else match[0]


def _without_dashed_qualifier(title: str) -> str:
    """Cut the title at the first dash that only a qualifier follows.

    A run that stops at another word rules out every dash inside it, so the
    search goes on from where the run stopped.
    """
    position = 0
    while dash := _DASH.search(title, position):
        run = _DASHED_RUN.match(title, dash.end())
        if run is None:
            position = dash.end()
        elif run.end() < len(title):
            position = run.end(1)
        else:
            return title[: dash.start()] if _NAMES_AN_EDITION.search(run[1]) else title
    return title


def strip_edition_qualifiers(title: str) -> str:
    """Remove edition qualifiers from an album title, in brackets or after a dash.

    A title that is nothing but a qualifier stays as it is. Every run of
    whitespace becomes one space.

    >>> strip_edition_qualifiers("Nevermind (30th Anniversary Super Deluxe Edition)")
    'Nevermind'
    >>> strip_edition_qualifiers("1989 (Taylor's Version) [Deluxe]")
    "1989 (Taylor's Version)"
    >>> strip_edition_qualifiers("Live at Leeds (Live / Remastered)")
    'Live at Leeds (Live / Remastered)'
    """
    spaced = " ".join(title.split())
    without_brackets = _BRACKETED_RUN.sub(_without_bracketed_qualifier, spaced)
    return _without_dashed_qualifier(without_brackets).strip() or spaced


def _comparable(text: str) -> str:
    """The normalized text, or the text itself when it is only symbols."""
    return normalize_for_comparison(text) or text.lower()


@define(frozen=True, slots=True)
class AlbumDescription:
    """An album as the identity question sees it.

    ``artists`` is empty when the album has no single artist.
    """

    title: str
    artists: tuple[ArtistCredit, ...] = ()

    @property
    def primary_artist(self) -> str | None:
        """The first credited name."""
        return self.artists[0].credited_name if self.artists else None


def describe_album(album: Album) -> AlbumDescription:
    """A canonical album, as the identity question sees it."""
    return AlbumDescription(title=album.title, artists=album.artists)


# ---------------------------------------------------------------------------
# Agreement with a MusicBrainz release group
# ---------------------------------------------------------------------------


# Apple ends the title of an EP or a single with its format.
_FORMAT_ENDING: Final = re.compile(r"\s+-\s+(EP|Single)$", re.IGNORECASE)
# Another version of an album often has the album's own title. The words that
# say so, by MusicBrainz secondary type.
_VERSION_WORDS: Final[Mapping[str, re.Pattern[str]]] = {
    "live": re.compile(r"\blive\b", re.IGNORECASE),
    "remix": re.compile(r"\bremix(?:es|ed)?\b", re.IGNORECASE),
    "demo": re.compile(r"\bdemos?\b", re.IGNORECASE),
}


def work_title(title: str) -> str:
    """The title without its edition and its format, for a search or a comparison.

    >>> work_title("Swim (Deluxe Edition) - Single")
    'Swim'
    """
    without_format = _FORMAT_ENDING.sub("", strip_edition_qualifiers(title))
    return strip_edition_qualifiers(without_format)


def _stated_format(title: str) -> str | None:
    """The release-group type that the title's ending names, or None."""
    ending = _FORMAT_ENDING.search(strip_edition_qualifiers(title))
    return ending[1].lower() if ending else None


def titles_agree(one: str, other: str) -> bool:
    """Whether two titles name one work, once both are normalized."""
    return _comparable(work_title(one)) == _comparable(work_title(other))


def names_release_group(description: AlbumDescription, group: ReleaseGroup) -> bool:
    """Whether the title and the primary credit both name the release group.

    Nothing is fuzzy. A title of one of the editions that led to the group
    agrees too. A live, remix or demo group agrees only when the album's title
    says that it is one, and a title that ends in "- EP" or "- Single" agrees
    only with a group of that type. An album with no single artist never agrees, because
    compilations share titles.
    """
    if description.primary_artist is None or group.primary_credit is None:
        return False
    if _comparable(description.primary_artist) != _comparable(group.primary_credit):
        return False
    if any(
        kind in group.secondary_types and not words.search(description.title)
        for kind, words in _VERSION_WORDS.items()
    ):
        return False
    if _stated_format(description.title) not in {None, group.album_type}:
        return False
    return any(
        titles_agree(description.title, title)
        for title in (group.title, *group.edition_titles)
    )


def agreeing_release_groups(
    description: AlbumDescription, groups: Iterable[ReleaseGroup]
) -> tuple[ReleaseGroup, ...]:
    """The distinct release groups that an album's title and credit name.

    Exactly one identifies the album. More than one is a tie, which identifies
    nothing: the caller reports it.
    """
    return tuple(
        {
            group.mbid: group
            for group in groups
            if names_release_group(description, group)
        }.values()
    )


# ---------------------------------------------------------------------------
# The import-path minter's album half
# ---------------------------------------------------------------------------


@define(frozen=True, slots=True)
class AlbumResolutionRules(ServiceIdRules[AlbumDescription, Album]):
    """The album rules: a connector album id decides, a title never does."""

    @override
    def describe(self, entity: Album) -> AlbumDescription:
        return describe_album(entity)

    @override
    def id_evidence(self) -> AlbumEvidence:
        return calculate_album_confidence("connector_id")


@define(frozen=True, slots=True)
class AlbumSource:
    """Where one connector payload places its track.

    ``key`` is the payload's track identifier. ``placement`` is None when the
    caller holds no album statement. ``track_artists`` are the
    track's own credits, which stand in when the service states no album
    credit (Apple, Tidal).
    """

    key: str
    placement: ConnectorAlbumPlacement | None
    track_artists: tuple[ConnectorArtistCredit, ...] = field(converter=tuple)


@define(frozen=True, slots=True)
class AlbumClaim:
    """A payload that puts its track on a connector album."""

    key: str
    identifier: str
    album_artists: tuple[ConnectorArtistCredit, ...]
    track_artists: tuple[ConnectorArtistCredit, ...]


@define(frozen=True, slots=True)
class AlbumIntake:
    """What a batch of payloads claims about albums, before any probe."""

    claims: tuple[AlbumClaim, ...]

    @property
    def identifiers(self) -> list[str]:
        """The identifiers the claims name, first sighting first."""
        return list(dict.fromkeys(claim.identifier for claim in self.claims))

    @property
    def credits(self) -> dict[str, tuple[ConnectorArtistCredit, ...]]:
        """The album credits per identifier; empty for an album with no single artist.

        In the order of the new album's ``artists``. Each keeps the service's
        artist id, through which the credit finds its canonical artist.
        """
        claims: dict[str, list[AlbumClaim]] = {}
        for claim in self.claims:
            claims.setdefault(claim.identifier, []).append(claim)
        return {
            identifier: _album_credits(group) for identifier, group in claims.items()
        }


# Where one credited name can join the next. Apple states a joint credit as one
# string.
_CREDIT_JOIN: Final = re.compile(
    r"\s*,\s|\s(?:&|\+|x|and|with|feat\.?|ft\.?|featuring|vs\.?)\s", re.IGNORECASE
)


def _majority_credit(
    primaries: Sequence[ConnectorArtistCredit],
) -> tuple[ConnectorArtistCredit, ...]:
    """The credit of more than half of the tracks; empty when no name has that many.

    A joint credit counts for its leading name when that name also stands
    alone on one of the tracks. Without that evidence it stays whole, because
    "Simon & Garfunkel" is one name.
    """
    alone: dict[str, ConnectorArtistCredit] = {}
    for credit in primaries:
        _ = alone.setdefault(_comparable(credit.credited_name), credit)

    def counted_as(name: str) -> str:
        leading = (
            _comparable(name[: join.start()]) for join in _CREDIT_JOIN.finditer(name)
        )
        return next((lead for lead in leading if lead in alone), _comparable(name))

    tally = Counter(counted_as(credit.credited_name) for credit in primaries)
    return tuple(
        alone[name] for name, tracks in tally.items() if tracks * 2 > len(primaries)
    )


def _album_credits(claims: Sequence[AlbumClaim]) -> tuple[ConnectorArtistCredit, ...]:
    """The credits that one connector album's claims give it.

    The service's own album credit wins. Without one, the album is by the
    primary artist of more than half of its tracks, as in the backfill.
    """
    stated = next((c.album_artists for c in claims if c.album_artists), None)
    if stated is None:
        stated = _majority_credit([
            claim.track_artists[0] for claim in claims if claim.track_artists
        ])
    if stated and is_various_artists(stated[0].credited_name):
        return ()
    return stated


@define(frozen=True, slots=True)
class AlbumMintingPlan:
    """The album :class:`~src.domain.matching.minting.MintingPlan`."""

    def outstanding(self, source: AlbumSource, canonical: Track) -> AlbumSource | None:
        """The source, unless its canonical is on an album already."""
        return source if canonical.album_id is None else None

    def intake(
        self,
        connector: str,
        sources: Sequence[AlbumSource],
        canonicals: Mapping[str, Track],
    ) -> AlbumIntake:
        """One claim for each canonical that a payload puts on a service's album.

        A track is on one album, so when payloads disagree the first decides.
        An album minted for the others would have no track.
        """
        if connector in NAME_KEYED_CONNECTORS:
            return AlbumIntake(claims=())
        claims: dict[UUID, AlbumClaim] = {}
        for source in sources:
            placement = source.placement
            if not (placement and placement.album_identifier and placement.title):
                continue
            _ = claims.setdefault(
                canonicals[source.key].id,
                AlbumClaim(
                    key=source.key,
                    identifier=placement.album_identifier,
                    album_artists=placement.artists,
                    track_artists=source.track_artists,
                ),
            )
        return AlbumIntake(claims=tuple(claims.values()))

    def describe(
        self, intake: AlbumIntake, stored: Mapping[str, ConnectorAlbum]
    ) -> list[Described[str, AlbumDescription]]:
        """The claimed identifiers that have a stored record."""
        credits = intake.credits
        return [
            Described(
                key=identifier,
                description=AlbumDescription(
                    title=stored[identifier].title,
                    artists=tuple(
                        ArtistCredit(
                            credited_name=credit.credited_name,
                            join_phrase=credit.join_phrase,
                        )
                        for credit in credits[identifier]
                    ),
                ),
                strong_id=str(stored[identifier].id),
                name_key=None,
            )
            for identifier in intake.identifiers
            if identifier in stored
        ]

    def rules(self, config: MatchingConfig) -> AlbumResolutionRules:
        """A connector album id decides; a title never does."""
        return AlbumResolutionRules(config)

    def create(
        self, description: AlbumDescription, record: ConnectorAlbum, *, user_id: str
    ) -> Album:
        """An album under its title without the edition, which the record keeps."""
        del record
        return Album(
            title=strip_edition_qualifiers(description.title),
            user_id=user_id,
            artists=description.artists,
            is_various=not description.artists,
        )

    def mapping_ends(self, entity: Album, record: ConnectorAlbum) -> Mapping[str, UUID]:
        """The ``album_mappings`` columns."""
        return {"album_id": entity.id, "connector_album_id": record.id}


def album_links(
    intake: AlbumIntake,
    canonicals: Mapping[str, Track],
    owner_ids: Mapping[str, UUID],
) -> dict[UUID, UUID]:
    """The album (value) that a batch's claims earn each track (key).

    Ordered by track, so two batches that fill the same tracks lock them in
    one order.
    """
    return dict(
        sorted(
            (canonicals[claim.key].id, owner_ids[claim.identifier])
            for claim in intake.claims
            if claim.identifier in owner_ids
        )
    )
