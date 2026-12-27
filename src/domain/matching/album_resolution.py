"""Which album a title or an id names, when an import mints one, and which join.

**Titles.** An edition is the same album on another pressing: a remaster, a
deluxe or anniversary edition, a mono mix. A re-recording, a concert, or a
remix album is a different work. The rule errs toward two albums: a wrong split
can be joined later by its release group, and a wrong merge cannot be undone.

**Joining by barcode.** A barcode names the product, so two albums with one barcode
join when the title and the artist agree and nothing speaks against it, also where
the name alone proves too little: a self-titled album, a single, a plain reissue.
See :func:`joined_by_barcode`.

**Joining by name.** An import mints an album from the service's own album id
and never from a title. A second service album joins the first only when both
have one name (the title without its edition, and the whole credit),
:func:`joins_by_name` allows it for both, and nothing says that they are two
works. A wrong join deletes an album and cannot be undone, and a duplicate can
be joined later, so every doubt keeps them apart.

Migration 068 joins nothing: the payloads it reads do not say what is an album
and what is a single. It carries a frozen SQL copy of
:func:`strip_edition_qualifiers` in ``persistence/database/backfills.py``, and
``tests/integration/repositories/test_album_backfill.py`` pins the two to each
other.

**MusicBrainz.** A release group that a name search found is an album's only
when the title without its edition and the primary credit are both equal. One
that the album's barcode led to needs one of the two, because a label can reuse
a barcode. No identity is better than a wrong one. Two albums on one release
group are not yet one album: they join by the rule for names, see
:func:`joined_by_release_group`.
"""

from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from datetime import datetime
from itertools import combinations, starmap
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
from src.domain.matching.text_normalization import comparison_key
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


@define(frozen=True, slots=True)
class AlbumDescription:
    """An album as the identity question sees it.

    ``artists`` is empty when the album has no single artist. The rest is what
    :func:`joins_by_name` and :func:`_are_two_works` weigh, and each is empty when
    it is not known:

    - ``credit``: every credited name, comparable. ``artists`` can be a guess
      from the user's tracks. This is not.
    - ``formats``: what the services call the album ("album", "single"), and
      MusicBrainz after them.
    - ``versions``: the MusicBrainz secondary types.
    - ``plain_years``: the release years of the editions that do not say in
      their title that they are one.
    - ``artist_ids``: the primary artist, as pairs of a service and its id.
    - ``is_various``: a service credits it to various artists.
    """

    title: str
    artists: tuple[ArtistCredit, ...] = ()
    credit: tuple[str, ...] = ()
    formats: frozenset[str] = frozenset()
    versions: frozenset[str] = frozenset()
    release_group: str | None = None
    plain_years: frozenset[int] = frozenset()
    artist_ids: frozenset[tuple[str, str]] = frozenset()
    is_various: bool = False

    @property
    def primary_artist(self) -> str | None:
        """The first credited name."""
        return self.artists[0].credited_name if self.artists else None


def describe_album(album: Album) -> AlbumDescription:
    """A canonical album, as MusicBrainz is asked about it."""
    return AlbumDescription(title=album.title, artists=album.artists)


def _plain_years(records: Iterable[ConnectorAlbum]) -> frozenset[int]:
    return frozenset(
        year
        for record in records
        if (year := record.release_year) is not None
        and strip_edition_qualifiers(record.title) == " ".join(record.title.split())
    )


@define(frozen=True, slots=True)
class ShelvedAlbum:
    """An album that a user has, with what the services and its tracks say of it.

    ``editions`` are the service albums mapped to it, MusicBrainz aside.
    ``line_up`` is the credit that all of the user's tracks on it have, and empty
    when they differ. ``track_artist_ids`` are the services' ids of its tracks'
    primary artists.
    """

    album: Album
    created_at: datetime
    tracks: int
    editions: tuple[ConnectorAlbum, ...] = ()
    line_up: tuple[str, ...] = ()
    track_artist_ids: frozenset[tuple[str, str]] = frozenset()

    @property
    def service_formats(self) -> frozenset[str]:
        """What the services call its editions."""
        return frozenset(e.format for e in self.editions if e.format)

    @property
    def description(self) -> AlbumDescription:
        """The album, as the identity question sees it."""
        stated = [edition for edition in self.editions if edition.artists]
        names = (
            [credit.credited_name for credit in self.album.artists]
            if stated
            else self.line_up
        )
        formats = self.service_formats
        if formats and self.album.album_type:
            formats |= {self.album.album_type}
        return AlbumDescription(
            title=self.album.title,
            artists=self.album.artists,
            credit=_whole_credit(names),
            formats=formats,
            versions=self.album.secondary_types,
            release_group=self.album.release_group_mbid,
            plain_years=_plain_years(self.editions),
            artist_ids=frozenset(
                (edition.connector_name, identifier)
                for edition in stated
                if (identifier := edition.artists[0].connector_artist_identifier)
            )
            or self.track_artist_ids,
            is_various=self.album.is_various
            and any(is_various_artists(e.artists[0].credited_name) for e in stated),
        )


# ---------------------------------------------------------------------------
# Joining by name
# ---------------------------------------------------------------------------


type AlbumName = tuple[str, tuple[str, ...]]
"""The title without its edition, and the whole credit, both comparable."""

# Titles that one artist gives to more than one work. The list cannot be
# complete: it only saves a duplicate from resting on the other rules alone.
_REUSED_TITLE: Final = re.compile(
    r"\b(?:greatest|best of|hits|anthology|collections?|essentials?|singles|gold|"
    r"remixes|christmas|(?:peel|bbc|radio) sessions?|ao vivo|en vivo|"
    r"grandes [e\u00e9]xitos|original album (?:classics|series)|audiotree|"
    r"live (?:at|from|in|on))\b"
    r"|\u30d9\u30b9\u30c8"  # "best", which Japanese joins to the next word
    r"|^(?:live|(?:mtv )?unplugged|acoustic|demos?|remix(?:ed)?|instrumentals?|"
    r"untitled|b-sides|sessions?|split(?: (?:ep|lp|single|7\"))?)$",
    re.IGNORECASE,
)


def _whole_credit(names: Iterable[str]) -> tuple[str, ...]:
    """Every credited name, comparable. Empty for a various-artists credit."""
    names = tuple(names)
    if any(is_various_artists(name) for name in names):
        return ()
    return tuple(comparison_key(name) for name in names)


def _album_name(title: str, credit: tuple[str, ...]) -> AlbumName:
    return strip_edition_qualifiers(title).lower(), credit


def _title_is_reused(title: str, credit: tuple[str, ...]) -> bool:
    """Whether the artist can have another work with the title.

    The album is named after its artist, or the title is one that artists use
    again.
    """
    plain = strip_edition_qualifiers(title)
    return comparison_key(plain) in {*credit, " and ".join(credit)} or bool(
        _REUSED_TITLE.search(plain)
    )


def joins_by_name(description: AlbumDescription) -> bool:
    """Whether the album's name can stand for the album.

    It cannot when the album may share it with another work of the same artist:

    - Its whole credit is not known, or it has no single artist.
    - No service says that it is an album, or MusicBrainz or a service calls it
      something else: a single, an EP, a compilation, or a live, remix or demo
      version that its title does not mention.
    - It is named after its artist, or its title is one that artists use again.
    """
    return (
        bool(description.credit)
        and description.formats == frozenset({"album"})
        and "compilation" not in description.versions
        and not _unstated_version(description, description.versions)
        and not _title_is_reused(description.title, description.credit)
    )


def _are_filed_apart(one: AlbumDescription, other: AlbumDescription) -> bool:
    """Whether MusicBrainz or a service says that two albums are different works.

    They are on different release groups, or one service files them under different
    artists.
    """
    if (
        one.release_group
        and other.release_group
        and one.release_group != other.release_group
    ):
        return True
    services = {service for service, _ in one.artist_ids} & {
        service for service, _ in other.artist_ids
    }
    return any(
        not {pair for pair in one.artist_ids if pair[0] == service} & other.artist_ids
        for service in services
    )


def _are_two_works(one: AlbumDescription, other: AlbumDescription) -> bool:
    """Whether anything says that two albums with one name are different works.

    They are filed apart, or they came out in different years, and neither title
    says "edition". A piece recorded twice and a new film's score look like this. So
    does a plain reissue, which stays a duplicate.
    """
    if _are_filed_apart(one, other):
        return True
    return bool(one.plain_years and other.plain_years) and not (
        one.plain_years & other.plain_years
    )


def _any_two_works(descriptions: Iterable[AlbumDescription]) -> bool:
    return any(starmap(_are_two_works, combinations(descriptions, 2)))


def settle_names(
    described: Sequence[Described[str, AlbumDescription]],
    shelved: Iterable[ShelvedAlbum],
) -> tuple[list[Described[str, AlbumDescription]], dict[Hashable, list[Album]]]:
    """Which names may decide, and the one album that each of them reaches.

    ``described`` are service albums that no album holds yet, and ``shelved``
    the user's albums that may have their names. A name decides nothing when
    two of the user's albums can be meant, or when two of all the albums that
    have it are different works.
    """
    reached: dict[Hashable, list[Album]] = defaultdict(list)
    namesakes: dict[Hashable, list[AlbumDescription]] = defaultdict(list)
    for one in shelved:
        description = one.description
        if joins_by_name(description):
            name = _album_name(description.title, description.credit)
            reached[name].append(one.album)
            namesakes[name].append(description)
    for item in described:
        if item.name_key is not None:
            namesakes[item.name_key].append(item.description)
    contested = {
        name
        for name, descriptions in namesakes.items()
        if len(reached.get(name, ())) > 1 or _any_two_works(descriptions)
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
    name, and the track gets neither. A track credits one name here, so the
    album must be by that artist alone. Ordered by track.
    """
    by_name: dict[AlbumName, list[AlbumDescription]] = defaultdict(list)
    ids: dict[AlbumName, UUID] = {}
    for one in shelved:
        if one.album.artists:
            primary = _whole_credit([one.album.artists[0].credited_name])
            name = _album_name(one.album.title, primary)
            by_name[name].append(one.description)
            ids[name] = one.album.id
    placements: dict[UUID, UUID] = {}
    for tracks in named:
        name = _album_name(tracks.title, _whole_credit([tracks.credit]))
        albums = by_name.get(name, [])
        if (
            len(albums) == 1
            and albums[0].credit == name[1]
            and joins_by_name(albums[0])
        ):
            placements.update(dict.fromkeys(tracks.track_ids, ids[name]))
    return dict(sorted(placements.items()))


# ---------------------------------------------------------------------------
# Joining by barcode
# ---------------------------------------------------------------------------


# What the services call a release that is shorter than an album.
_SHORT_FORMATS: Final[frozenset[str]] = frozenset({"single", "ep"})
_LONG_FORMATS: Final[frozenset[str]] = frozenset({"album", "compilation"})
# Where one credited name can join the next. Apple states a joint credit as one
# string.
_CREDIT_JOIN: Final = re.compile(
    r"\s*,\s|\s(?:&|\+|x|and|with|feat\.?|ft\.?|featuring|vs\.?)\s", re.IGNORECASE
)


def _have_one_first_artist(one: AlbumDescription, other: AlbumDescription) -> bool:
    """Whether two albums are by one artist first, or both by various artists.

    A joint name counts by its first too: "Karen O & Danger Mouse" and "Karen O".
    """
    if one.primary_artist is None or other.primary_artist is None:
        return one.is_various and other.is_various
    first, second = one.primary_artist, other.primary_artist
    return (
        comparison_key(first) == comparison_key(second)
        or comparison_key(_leading_name(first)) == comparison_key(second)
        or comparison_key(first) == comparison_key(_leading_name(second))
    )


def _leading_name(credit: str) -> str:
    join = _CREDIT_JOIN.search(credit)
    return credit[: join.start()] if join else credit


def _are_two_products(one: AlbumDescription, other: AlbumDescription) -> bool:
    """Whether anything says that a label reused the barcode of two albums.

    - They are filed apart.
    - They are not by one artist.
    - One is called a single or an EP, and the other an album.

    Different years say nothing, since the services date one product differently.
    """
    return (
        _are_filed_apart(one, other)
        or not _have_one_first_artist(one, other)
        or bool(one.formats & _SHORT_FORMATS and other.formats & _LONG_FORMATS)
        or bool(one.formats & _LONG_FORMATS and other.formats & _SHORT_FORMATS)
    )


def joined_by_barcode(shelved: Iterable[ShelvedAlbum]) -> dict[UUID, UUID]:
    """Which album (value) each duplicate (key) becomes part of.

    Two albums meet when an edition of each has the same barcode and they have one
    title without its edition and its format. Two can also meet through a third.
    When any two of those that meet are two products, none of them joins. The album
    that the user has had for longest stays.
    """
    meeting: dict[tuple[str, str], list[ShelvedAlbum]] = {}
    for one in shelved:
        title = comparison_key(work_title(one.album.title))
        keys = {(edition.barcode, title) for edition in one.editions if edition.barcode}
        met = {id(group): group for key in keys if (group := meeting.get(key))}
        together = [*(album for group in met.values() for album in group), one]
        for key, group in meeting.items():
            if id(group) in met:
                meeting[key] = together
        meeting.update(dict.fromkeys(keys, together))
    joined: dict[UUID, UUID] = {}
    for group in {id(group): group for group in meeting.values()}.values():
        if not any(
            starmap(_are_two_products, combinations([o.description for o in group], 2))
        ):
            joined.update(_part_of_the_oldest(group))
    return joined


def is_edition_of(one: ShelvedAlbum, record: ConnectorAlbum) -> bool:
    """Whether a service album is the same product as an edition of the user's album.

    The rule of :func:`joined_by_barcode`, for one that no album holds.
    """
    description = AlbumDescription(
        title=record.title,
        artists=_canonical_credits(
            ()
            if record.artists and is_various_artists(record.artists[0].credited_name)
            else record.artists
        ),
        formats=frozenset({record.format} if record.format else ()),
        artist_ids=frozenset(
            (record.connector_name, credit.connector_artist_identifier)
            for credit in record.artists[:1]
            if credit.connector_artist_identifier
        ),
        is_various=any(is_various_artists(c.credited_name) for c in record.artists[:1]),
    )
    return (
        record.barcode in {edition.barcode for edition in one.editions} - {None}
        and titles_agree(one.album.title, record.title)
        and not _are_two_products(one.description, description)
    )


# ---------------------------------------------------------------------------
# Joining by release group
# ---------------------------------------------------------------------------


def _part_of_the_oldest(group: Iterable[ShelvedAlbum]) -> dict[UUID, UUID]:
    """Each album but the one that the user has had for longest, with that one.

    So its page keeps its address. Of several from one moment, the one with the most
    tracks stays.
    """
    kept, *others = sorted(
        group, key=lambda one: (one.created_at, -one.tracks, one.album.id)
    )
    return {one.album.id: kept.album.id for one in others}


def _namesakes(group: Sequence[ShelvedAlbum]) -> list[ShelvedAlbum]:
    """The albums of one release group that join by the rule for names."""
    named = [one for one in group if joins_by_name(one.description)]
    descriptions = [one.description for one in named]
    if len({one.credit for one in descriptions}) > 1 or _any_two_works(descriptions):
        return []
    return named


def joined_by_release_group(shelved: Iterable[ShelvedAlbum]) -> dict[UUID, UUID]:
    """Which album (value) each duplicate (key) becomes part of.

    The album that the user has had for longest stays. Only albums with one title join. A barcode can lead an album to the group of
    another by the same artist, and a join cannot be undone.
    """
    groups: dict[tuple[str, str], list[ShelvedAlbum]] = defaultdict(list)
    for one in shelved:
        if mbid := one.album.release_group_mbid:
            title = comparison_key(work_title(one.album.title))
            groups[mbid, title].append(one)
    joined: dict[UUID, UUID] = {}
    for group in groups.values():
        if namesakes := _namesakes(group):
            joined.update(_part_of_the_oldest(namesakes))
    return joined


# ---------------------------------------------------------------------------
# The credit that a service states
# ---------------------------------------------------------------------------


def with_stated_credit(
    album: Album, stated: Iterable[Sequence[ConnectorArtistCredit]]
) -> Album:
    """The album with the credit that its primary editions state, the first's first.

    Without one, an album's credit goes by the user's own tracks, which makes
    a compilation with one saved track an album of that track's artist. The
    album comes back as it is when one of the editions states what it has: services
    write a joint credit in different ways.
    """
    credits = [one for one in stated if one]
    if not credits or any(_states_the_credit_of(album, one) for one in credits):
        return album
    if is_various_artists(credits[0][0].credited_name):
        return evolve(album, artists=(), is_various=True)
    return evolve(album, artists=_canonical_credits(credits[0]), is_various=False)


def _states_the_credit_of(
    album: Album, stated: Sequence[ConnectorArtistCredit]
) -> bool:
    if is_various_artists(stated[0].credited_name):
        return album.is_various
    return [comparison_key(credit.credited_name) for credit in album.artists] == [
        comparison_key(credit.credited_name) for credit in stated
    ]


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


def stated_format(title: str) -> str | None:
    """The format that the title's ending names ("ep" or "single"), or None."""
    ending = _FORMAT_ENDING.search(strip_edition_qualifiers(title))
    return ending[1].lower() if ending else None


def titles_agree(one: str, other: str) -> bool:
    """Whether two titles name one work, once both are normalized."""
    return comparison_key(work_title(one)) == comparison_key(work_title(other))


def _calls_it_otherwise(formats: frozenset[str], group_type: str | None) -> bool:
    """Whether MusicBrainz has an album where the services have a single, or back."""
    if not formats:
        return False
    if group_type in _SHORT_FORMATS:
        return not formats & _SHORT_FORMATS
    return group_type == "album" and formats <= _SHORT_FORMATS


def names_release_group(description: AlbumDescription, group: ReleaseGroup) -> bool:
    """Whether the title and the primary credit both name the release group.

    Nothing is fuzzy. A live, remix or demo group agrees only when the album's title
    says that it is one, and a title that ends in "- EP" or "- Single" agrees
    only with a group of that type. A single or EP group never agrees with what
    the services call an album, nor an album group with what they call a single:
    the two often share a title. An album with no single artist never agrees,
    because compilations share titles.
    """
    if description.primary_artist is None or group.primary_credit is None:
        return False
    if comparison_key(description.primary_artist) != comparison_key(
        group.primary_credit
    ):
        return False
    if _unstated_version(description, group.secondary_types):
        return False
    if stated_format(description.title) not in {None, group.album_type}:
        return False
    if _calls_it_otherwise(description.formats, group.album_type):
        return False
    return titles_agree(description.title, group.title)


def release_group_by_barcode(
    description: AlbumDescription, hits: Sequence[ReleaseGroup]
) -> ReleaseGroup | None:
    """The one release group that an album's barcodes lead to, or None.

    The title or the primary credit must be the album's own: a hit where both
    differ is another product under a reused barcode. An album with no single
    artist has only its title to agree by.
    """
    if len({hit.mbid for hit in hits}) != 1:
        return None
    artist = description.primary_artist
    return next(
        (
            hit
            for hit in hits
            if any(
                titles_agree(description.title, title)
                for title in (hit.title, *hit.edition_titles)
            )
            or (
                artist is not None
                and hit.primary_credit is not None
                and comparison_key(artist) == comparison_key(hit.primary_credit)
            )
        ),
        None,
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

    def describe(
        self, record: ConnectorAlbum, artists: Sequence[ConnectorArtistCredit]
    ) -> AlbumDescription:
        """A claimed service album, with the credits that its new album gets."""
        claims = [
            claim
            for claim in self.claims
            if claim.identifier == record.connector_album_identifier
        ]
        stated = next((c.album_artists for c in claims if c.album_artists), ())
        line_ups = {
            tuple(credit.credited_name for credit in claim.track_artists)
            for claim in claims
        }
        names = (
            [credit.credited_name for credit in stated]
            if stated
            # Without an album credit, only what all of its tracks agree on.
            else next(iter(line_ups))
            if len(line_ups) == 1
            else ()
        )
        primaries = stated[:1] or [
            claim.track_artists[0] for claim in claims if claim.track_artists
        ]
        return AlbumDescription(
            title=record.title,
            artists=_canonical_credits(artists),
            credit=_whole_credit(names),
            formats=frozenset({record.format} if record.format else ()),
            release_group=record.release_group_mbid,
            plain_years=_plain_years([record]),
            artist_ids=frozenset(
                (record.connector_name, credit.connector_artist_identifier)
                for credit in primaries
                if credit.connector_artist_identifier
            ),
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
        _ = alone.setdefault(comparison_key(credit.credited_name), credit)

    def counted_as(name: str) -> str:
        leading = (
            comparison_key(name[: join.start()]) for join in _CREDIT_JOIN.finditer(name)
        )
        return next((lead for lead in leading if lead in alone), comparison_key(name))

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
        """The claimed identifiers that have a stored record.

        The name key is the album's name, if the album can join by it.
        """
        credits = intake.credits
        described: list[Described[str, AlbumDescription]] = []
        for identifier in intake.identifiers:
            if (record := stored.get(identifier)) is None:
                continue
            description = intake.describe(record, credits[identifier])
            described.append(
                Described(
                    key=identifier,
                    description=description,
                    strong_id=str(record.id),
                    name_key=_album_name(description.title, description.credit)
                    if joins_by_name(description)
                    else None,
                )
            )
        return described

    def rules(self, config: MatchingConfig) -> AlbumResolutionRules:
        """A connector album id decides, then a name that may."""
        return AlbumResolutionRules(config)

    def create(self, description: AlbumDescription, *, user_id: str) -> Album:
        """An album under its title without the edition, which the record keeps."""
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
