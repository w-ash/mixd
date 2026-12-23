"""Which album a title or an id names, when an import mints one, and which join.

**Titles.** An edition is the same album on another pressing: a remaster, a
deluxe or anniversary edition, a mono mix. A re-recording, a concert, or a
remix album is a different work. The rule errs toward two albums: a wrong split
can be joined later by its release group, and a wrong merge cannot be undone.

**Joining by name.** An import mints an album from the service's own album id
and never from a title. A second service album joins the first when both have
one name, which is the title without its edition and the primary credit, and
:func:`joins_by_name` allows it for both. It refuses what often shares a name
with another work: singles and EPs, self-titled albums, collections, and albums
with no single artist. Those stay apart until MusicBrainz says otherwise.

Migration 068 carries a frozen SQL copy of :func:`strip_edition_qualifiers` and
:func:`joins_by_name` in ``persistence/database/backfills.py``.
``tests/integration/repositories/test_album_backfill.py`` and
``tests/integration/services/test_album_joins.py`` pin the copies to them.

**MusicBrainz.** A release group is an album's only when the title without its
edition and the primary credit are both equal. No identity is better than a
wrong one. Two albums on one release group are one album, unless a service
calls just one of them a single: see :func:`joined_by_release_group`.
"""

from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from datetime import datetime
import re
from typing import Final, override
from uuid import UUID

from attrs import define, evolve, field

from src.domain.entities.album import Album, ConnectorAlbum, ConnectorAlbumPlacement
from src.domain.entities.artist import is_various_artists
from src.domain.entities.track import ArtistCredit, ConnectorArtistCredit, Track
from src.domain.matching.album_enrichment import ReleaseGroup
from src.domain.matching.canonical_resolution import Described, ResolutionEvidence
from src.domain.matching.config import MatchingConfig
from src.domain.matching.levelled_confidence import calculate_album_confidence
from src.domain.matching.minting import (
    NAME_KEYED_CONNECTORS,
    ServiceIdRules,
    price_evidence,
)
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

    ``artists`` is empty when the album has no single artist. ``formats`` is
    what MusicBrainz and the services call the album ("album", "single", "ep",
    "compilation"), and is empty when none of them says. ``versions`` are its
    MusicBrainz secondary types. ``only_title_track`` is set when each of the
    user's tracks on it is named after it.
    """

    title: str
    artists: tuple[ArtistCredit, ...] = ()
    formats: frozenset[str] = frozenset()
    versions: frozenset[str] = frozenset()
    release_group: str | None = None
    only_title_track: bool = False

    @property
    def primary_artist(self) -> str | None:
        """The first credited name."""
        return self.artists[0].credited_name if self.artists else None


def describe_album(album: Album) -> AlbumDescription:
    """A canonical album, as the identity question sees it."""
    return AlbumDescription(
        title=album.title,
        artists=album.artists,
        formats=frozenset({album.album_type} if album.album_type else ()),
        versions=album.secondary_types,
        release_group=album.release_group_mbid,
    )


@define(frozen=True, slots=True)
class ShelvedAlbum:
    """An album that a user has, with what the services and its tracks say of it.

    ``service_formats`` is what the services call its editions, MusicBrainz
    aside. ``tracks`` counts the user's tracks on it.
    """

    album: Album
    created_at: datetime
    tracks: int
    service_formats: frozenset[str]
    only_title_track: bool

    @property
    def description(self) -> AlbumDescription:
        """The album, as the identity question sees it."""
        described = describe_album(self.album)
        return evolve(
            described,
            formats=described.formats | self.service_formats,
            only_title_track=self.only_title_track,
        )


# ---------------------------------------------------------------------------
# Joining by name
# ---------------------------------------------------------------------------


type AlbumName = tuple[str, str]
"""The title without its edition, and the primary credit, both comparable."""

# Titles that one artist gives to more than one work.
_REUSED_TITLE: Final = re.compile(
    r"\b(?:greatest|best of|hits|anthology|collections?|essentials?|singles|gold)\b"
    r"|^(?:live|(?:mtv )?unplugged|acoustic|demos?|remix(?:es|ed)?|instrumentals?|"
    r"untitled|b-sides|sessions?)$",
    re.IGNORECASE,
)


def album_name(title: str, credit: str | None) -> AlbumName | None:
    """The name that two editions of one album share, or None without a credit."""
    if credit is None or is_various_artists(credit):
        return None
    return strip_edition_qualifiers(title).lower(), _comparable(credit)


def named_after(track_title: str, album_title: str) -> bool:
    """Whether a track is the album's title track, or a version of it."""
    return track_title.lower().startswith(strip_edition_qualifiers(album_title).lower())


def joins_by_name(description: AlbumDescription) -> bool:
    """Whether another album with the same name is the same work.

    A duplicate can be joined later and a wrong join cannot be undone, so an
    album that can share its name with another work is refused:

    - It has no single artist, or it is named after its artist.
    - Its title is one that artists use again ("Greatest Hits", "Live").
    - MusicBrainz or a service calls it a single, an EP or a compilation, or
      MusicBrainz calls it a live, remix or demo version that its title does
      not mention.
    - Nobody says what it is, and the user has only its title track. That is
      how the title track's single looks.
    """
    credit = description.primary_artist
    if credit is None:
        return False
    title = strip_edition_qualifiers(description.title)
    if title.lower() in {credit.lower(), _comparable(credit)}:
        return False
    if _REUSED_TITLE.search(title):
        return False
    if description.formats - {"album"} or "compilation" in description.versions:
        return False
    if _unstated_version(description, description.versions):
        return False
    return bool(description.formats) or not description.only_title_track


def _name_of(description: AlbumDescription) -> AlbumName | None:
    return album_name(description.title, description.primary_artist)


def settle_names(
    described: Sequence[Described[str, AlbumDescription]],
    shelved: Iterable[ShelvedAlbum],
) -> tuple[list[Described[str, AlbumDescription]], dict[Hashable, list[Album]]]:
    """Which names may decide, and the one album that each of them reaches.

    ``described`` are service albums that no album holds yet, and ``shelved``
    the user's albums that may have their names. A name decides nothing when
    two of the user's albums can be meant, or when the albums that have it are
    on different release groups.
    """
    reached: dict[Hashable, list[Album]] = defaultdict(list)
    groups: dict[Hashable, set[str]] = defaultdict(set)
    for one in shelved:
        name = _name_of(one.description)
        if name is None or not joins_by_name(one.description):
            continue
        reached[name].append(one.album)
        if one.album.release_group_mbid:
            groups[name].add(one.album.release_group_mbid)
    for item in described:
        if item.name_key is not None and item.description.release_group:
            groups[item.name_key].add(item.description.release_group)
    contested = {name for name, albums in reached.items() if len(albums) > 1} | {
        name for name, mbids in groups.items() if len(mbids) > 1
    }
    return (
        [
            evolve(item, name_key=None) if item.name_key in contested else item
            for item in described
        ],
        {name: albums for name, albums in reached.items() if name not in contested},
    )


@define(frozen=True, slots=True)
class NamedTracks:
    """Tracks that name an album, and that no service puts on one by its id."""

    title: str
    credit: str
    track_ids: tuple[UUID, ...] = field(converter=tuple)


def placements_by_name(
    named: Iterable[NamedTracks], shelved: Iterable[ShelvedAlbum]
) -> dict[UUID, UUID]:
    """The album (value) that each track (key) names, when only one has the name.

    A name states no format, so an LP and its single are two albums with one
    name, and the track gets neither. Ordered by track.
    """
    by_name: dict[AlbumName, list[ShelvedAlbum]] = defaultdict(list)
    for one in shelved:
        if (name := _name_of(one.description)) is not None:
            by_name[name].append(one)
    placements: dict[UUID, UUID] = {}
    for tracks in named:
        name = album_name(tracks.title, tracks.credit)
        albums = by_name.get(name, []) if name else []
        if len(albums) == 1 and joins_by_name(albums[0].description):
            placements.update(dict.fromkeys(tracks.track_ids, albums[0].album.id))
    return dict(sorted(placements.items()))


# ---------------------------------------------------------------------------
# Joining by release group
# ---------------------------------------------------------------------------


# What the services call a release that is shorter than an album.
_SHORT_FORMATS: Final[frozenset[str]] = frozenset({"single", "ep"})


def _one_work(group: Sequence[ShelvedAlbum]) -> Sequence[ShelvedAlbum]:
    """The albums of one release group that are safe to join.

    A title track's single has the album's title and artist, so it can carry
    the album's release group by mistake. An album that a service calls a
    single or an EP counts only when MusicBrainz calls the group so too, and
    no service calls another of these an album.
    """
    others = [one for one in group if not one.service_formats & _SHORT_FORMATS]
    group_is_short = all(one.album.album_type in _SHORT_FORMATS for one in group)
    if group_is_short and not any(one.service_formats for one in others):
        return group
    return others


def joined_by_release_group(shelved: Iterable[ShelvedAlbum]) -> dict[UUID, UUID]:
    """Which album (value) each duplicate (key) becomes part of.

    The album that the user has had for longest stays, so its page keeps its
    address. Of several from one moment, the one with the most tracks stays.
    """
    groups: dict[str, list[ShelvedAlbum]] = defaultdict(list)
    for one in shelved:
        if one.album.release_group_mbid:
            groups[one.album.release_group_mbid].append(one)
    joined: dict[UUID, UUID] = {}
    for group in groups.values():
        by_seniority = sorted(
            _one_work(group),
            key=lambda one: (one.created_at, -one.tracks, one.album.id),
        )
        joined.update({
            one.album.id: by_seniority[0].album.id for one in by_seniority[1:]
        })
    return joined


# ---------------------------------------------------------------------------
# The credit that a service states
# ---------------------------------------------------------------------------


def with_stated_credit(album: Album, stated: Sequence[ConnectorArtistCredit]) -> Album:
    """The album with the credit that its primary edition states.

    Without one, an album's credit goes by the user's own tracks, which makes
    a compilation with one saved track an album of that track's artist. The
    album comes back as it is when the names agree.
    """
    if not stated:
        return album
    if is_various_artists(stated[0].credited_name):
        return album if album.is_various else evolve(album, artists=(), is_various=True)
    if [_comparable(credit.credited_name) for credit in album.artists] == [
        _comparable(credit.credited_name) for credit in stated
    ]:
        return album
    return evolve(album, artists=_canonical_credits(stated), is_various=False)


def _canonical_credits(
    stated: Iterable[ConnectorArtistCredit],
) -> tuple[ArtistCredit, ...]:
    """A service's credits, as the credits of a canonical album."""
    return tuple(
        ArtistCredit(credited_name=credit.credited_name, join_phrase=credit.join_phrase)
        for credit in stated
    )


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


def _unstated_version(description: AlbumDescription, versions: frozenset[str]) -> bool:
    """Whether one of the versions is one that the title does not mention."""
    return any(
        kind in versions and not words.search(description.title)
        for kind, words in _VERSION_WORDS.items()
    )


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
    if _unstated_version(description, group.secondary_types):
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
    """The album rules: a connector album id decides, then a name that may."""

    @override
    def describe(self, entity: Album) -> AlbumDescription:
        return describe_album(entity)

    @override
    def id_evidence(self) -> AlbumEvidence:
        return calculate_album_confidence("connector_id")

    @override
    def same(
        self, description: AlbumDescription, candidate: AlbumDescription
    ) -> ResolutionEvidence | None:
        """The price of a shared name: :func:`settle_names` chose the candidates."""
        del description, candidate
        return price_evidence(
            calculate_album_confidence("stripped_title"), "artist_title", self.config
        )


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
    track_title: str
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

    def only_title_track(self, record: ConnectorAlbum) -> bool:
        """Whether each claimed track of a service album is named after it."""
        return all(
            named_after(claim.track_title, record.title)
            for claim in self.claims
            if claim.identifier == record.connector_album_identifier
        )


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
                    track_title=canonicals[source.key].title,
                    identifier=placement.album_identifier,
                    album_artists=placement.artists,
                    track_artists=source.track_artists,
                ),
            )
        return AlbumIntake(claims=tuple(claims.values()))

    def describe(
        self, intake: AlbumIntake, stored: Mapping[str, ConnectorAlbum]
    ) -> list[Described[str, AlbumDescription]]:
        """The claimed identifiers that have a stored record.

        The name key is the album's name, if the album can join by it.
        """
        credits = intake.credits
        described: list[Described[str, AlbumDescription]] = []
        for identifier in intake.identifiers:
            if (record := stored.get(identifier)) is None:
                continue
            description = AlbumDescription(
                title=record.title,
                artists=_canonical_credits(credits[identifier]),
                formats=frozenset({record.format} if record.format else ()),
                release_group=record.release_group_mbid,
                only_title_track=intake.only_title_track(record),
            )
            described.append(
                Described(
                    key=identifier,
                    description=description,
                    strong_id=str(record.id),
                    name_key=_name_of(description)
                    if joins_by_name(description)
                    else None,
                )
            )
        return described

    def rules(self, config: MatchingConfig) -> AlbumResolutionRules:
        """A connector album id decides, then a name that may."""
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


def tracks_named_only(
    connector: str, sources: Iterable[AlbumSource], canonicals: Mapping[str, Track]
) -> list[NamedTracks]:
    """The batch's tracks that name an album and have no service album id.

    A track that is on an album already is left out.
    """
    named: dict[tuple[str, str], dict[UUID, None]] = defaultdict(dict)
    for source in sources:
        track = canonicals.get(source.key)
        placement = source.placement
        if track is None or track.album_id is not None or not track.artists:
            continue
        if (
            placement
            and placement.album_identifier
            and connector not in NAME_KEYED_CONNECTORS
        ):
            continue
        title = track.album or (placement.title if placement else None)
        if title and title.strip():
            named[title, track.artists[0].credited_name][track.id] = None
    return [
        NamedTracks(title=title, credit=credit, track_ids=tuple(ids))
        for (title, credit), ids in named.items()
    ]
