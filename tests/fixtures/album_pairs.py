"""Pairs of service albums, and whether the second may join the first by name.

One table for each way that a join is decided: the domain rule, an import into a
database, and the SQL of migration 068. ``joins`` is what a listener would say,
except where the services say too little: then it is False, because a duplicate
can be joined later and a wrong join cannot be undone.
"""

from typing import Final

from attrs import define

from src.domain.entities.album_facts import AlbumFacts


@define(frozen=True)
class Edition:
    """What one service states about one of its albums.

    ``states_credit`` is False for a service that credits only the tracks.
    """

    title: str
    artists: tuple[str, ...] = ("Radiohead",)
    format: str | None = "album"
    released: str | None = "1997-05-21"
    service: str = "spotify"
    states_credit: bool = True
    artist_id: str | None = None
    barcode: str | None = None

    def ids(self) -> tuple[str, ...]:
        """The service's id of each artist: its own for each name."""
        named = tuple(f"{self.service}-{name.casefold()}" for name in self.artists)
        return (self.artist_id, *named[1:]) if self.artist_id else named

    def facts(self) -> AlbumFacts:
        return AlbumFacts(format=self.format, release_date=self.released)


@define(frozen=True)
class Pair:
    """Two editions, and whether they are one album."""

    id: str
    one: Edition
    other: Edition
    joins: bool = False


def _tidal(title: str, artists: tuple[str, ...] = ("Radiohead",), **said) -> Edition:
    return Edition(title, artists, service="tidal", states_credit=False, **said)


def _again(title: str, artist: str = "Caribou") -> Pair:
    """A title that names two works, where nothing but the title says so."""
    return Pair(
        f"reused: {title}",
        Edition(title, (artist,)),
        Edition(f"{title} (Deluxe Edition)", (artist,)),
    )


_LUX = ("Karen O", "Danger Mouse")
_KARAJAN = ("Ludwig van Beethoven", "Berliner Philharmoniker", "Herbert von Karajan")

ALBUM_PAIRS: Final[tuple[Pair, ...]] = (
    # ── one album ────────────────────────────────────────────────────────
    Pair(
        "plain and deluxe",
        Edition("OK Computer"),
        Edition("OK Computer (Deluxe Edition)", released="2009-03-24"),
        joins=True,
    ),
    Pair(
        "plain and remastered",
        Edition("Nevermind", ("Nirvana",), released="1991"),
        Edition("Nevermind - Remastered 2011", ("Nirvana",), released="2011-09-26"),
        joins=True,
    ),
    Pair(
        "deluxe and remastered",
        Edition("OK Computer (Deluxe)", released="2009"),
        Edition("OK Computer (Remastered)", released="2017"),
        joins=True,
    ),
    Pair(
        "spotify and tidal", Edition("OK Computer"), _tidal("OK Computer"), joins=True
    ),
    Pair(
        "one album under two ids",
        Edition("OK Computer"),
        Edition("ok computer", released="1997"),
        joins=True,
    ),
    Pair(
        "one year not known",
        Edition("OK Computer"),
        Edition("OK Computer", released=None),
        joins=True,
    ),
    Pair(
        "a joint credit and its edition",
        Edition("Lux Prima", _LUX, released="2019-03-15"),
        Edition("Lux Prima (Deluxe)", _LUX, released="2020"),
        joins=True,
    ),
    Pair(
        "a joint credit on two services",
        Edition("Lux Prima", _LUX, released="2019-03-15"),
        _tidal("Lux Prima", _LUX, released="2019-03-15"),
        joins=True,
    ),
    Pair(
        "accents and case",
        Edition("Ágætis byrjun", ("Sigur Rós",), artist_id="sr", released="1999"),
        Edition(
            "ÁGÆTIS BYRJUN (Remaster)", ("SIGUR ROS",), artist_id="sr", released="2019"
        ),
        joins=True,
    ),
    Pair(
        "an article in the credit",
        Edition("Abbey Road", ("The Beatles",), artist_id="b", released="1969"),
        Edition(
            "Abbey Road (Remastered)", ("Beatles",), artist_id="b", released="2009"
        ),
        joins=True,
    ),
    Pair(
        "a re-recording and its own edition",
        Edition("1989 (Taylor's Version)", ("Taylor Swift",), released="2023"),
        Edition("1989 (Taylor's Version) [Deluxe]", ("Taylor Swift",), released="2023"),
        joins=True,
    ),
    Pair(
        "a title of only symbols",
        Edition("÷", ("Ed Sheeran",), released="2017"),
        Edition("÷ (Deluxe)", ("Ed Sheeran",), released="2017"),
        joins=True,
    ),
    Pair(
        "a title that only contains a reused word",
        Edition("Golden Livery", ("Caribou",)),
        Edition("Golden Livery (Deluxe)", ("Caribou",)),
        joins=True,
    ),
    # ── nobody says what they are ────────────────────────────────────────
    Pair(
        "two unknown formats",
        Edition("OK Computer", format=None),
        Edition("OK Computer (Deluxe Edition)", format=None),
    ),
    Pair(
        "one unknown format",
        Edition("OK Computer"),
        Edition("OK Computer (Deluxe Edition)", format=None),
    ),
    # ── an album and something shorter or gathered ───────────────────────
    *(
        Pair(
            f"an album and its {other}",
            Edition("Swim", ("Caribou",)),
            Edition("Swim", ("Caribou",), format=other),
        )
        for other in ("single", "ep", "compilation")
    ),
    *(
        Pair(
            f"two of format {same}",
            Edition("Odessa", ("Caribou",), format=same),
            Edition("Odessa", ("Caribou",), format=same),
        )
        for same in ("single", "ep", "compilation")
    ),
    Pair(
        "apple names its single",
        Edition("Swim", ("Caribou",)),
        Edition("Swim - Single", ("Caribou",)),
    ),
    # ── the rest of the credit tells them apart ──────────────────────────
    Pair(
        "goldberg variations: gould and perahia",
        Edition("Goldberg Variations", ("Johann Sebastian Bach", "Glenn Gould")),
        Edition("Goldberg Variations", ("Johann Sebastian Bach", "Murray Perahia")),
    ),
    Pair(
        "goldberg variations, where only the tracks are credited",
        _tidal("Goldberg Variations", ("Johann Sebastian Bach", "Glenn Gould")),
        _tidal("Goldberg Variations", ("Johann Sebastian Bach", "Murray Perahia")),
    ),
    Pair(
        "four seasons: jansen and kennedy",
        Edition("The Four Seasons", ("Antonio Vivaldi", "Janine Jansen")),
        Edition("The Four Seasons (Deluxe)", ("Antonio Vivaldi", "Nigel Kennedy")),
    ),
    Pair(
        "one service credits half of a duo",
        Edition("Lux Prima", _LUX),
        Edition("Lux Prima", ("Karen O",)),
    ),
    Pair("a tribute", Edition("OK Computer"), Edition("OK Computer", ("Easy Star",))),
    # ── the same credit, and another recording ───────────────────────────
    Pair(
        "karajan's beethoven, 1963 and 1977",
        Edition("Beethoven: 9 Symphonies", _KARAJAN, released="1963"),
        Edition("Beethoven: 9 Symphonies", _KARAJAN, released="1977"),
    ),
    Pair(
        "halloween, 1978 and 2018",
        Edition("Halloween", ("John Carpenter",), released="1978-10-25"),
        Edition("Halloween", ("John Carpenter",), released="2018-10-19"),
    ),
    Pair(
        "a plain reissue looks the same",
        Edition("OK Computer"),
        Edition("OK Computer", released="2017-06-23"),
    ),
    # ── two artists with one name ────────────────────────────────────────
    Pair(
        "two bands with one name",
        Edition("Bloom", ("Nirvana",), artist_id="nirvana-uk", released="1991"),
        Edition("Bloom (Deluxe)", ("Nirvana",), artist_id="nirvana-us"),
    ),
    Pair(
        "two bands, where only the tracks are credited",
        _tidal("Bloom", ("Nirvana",), artist_id="nirvana-uk"),
        _tidal("Bloom", ("Nirvana",), artist_id="nirvana-us"),
    ),
    # ── named after the artist ───────────────────────────────────────────
    Pair(
        "blue and green", Edition("Weezer", ("Weezer",)), Edition("Weezer", ("Weezer",))
    ),
    Pair(
        "self-titled with an article",
        Edition("Beatles", ("The Beatles",)),
        Edition("The Beatles (Remastered)", ("The Beatles",)),
    ),
    # ── another version, by its title ────────────────────────────────────
    *(
        Pair(f"plain and {other}", Edition("OK Computer"), Edition(other))
        for other in (
            "OK Computer (Live)",
            "OK Computer (Live / Remastered)",
            "OK Computer (Demos)",
            "OK Computer (The Remixes)",
            "OK Computer (Acoustic Version)",
            "OK Computer (Radiohead's Version)",
            "OK Computer (Disc 2)",
            "OK Computer OKNOTOK 1997 2017",
        )
    ),
    # ── no single artist ─────────────────────────────────────────────────
    Pair(
        "two compilations with one title",
        Edition("Now 45", ("Various Artists",)),
        Edition("Now 45", ("Various Artists",)),
    ),
    # ── titles that artists use again ────────────────────────────────────
    _again("Greatest Hits", "Queen"),
    _again("The Best of Blur", "Blur"),
    _again("Gold", "ABBA"),
    _again("Anthology"),
    _again("The Singles Collection"),
    _again("The Essential Caribou"),
    _again("Live"),
    _again("MTV Unplugged"),
    _again("Remixed"),
    _again("The Remixes"),
    _again("Demos"),
    _again("Untitled"),
    _again("The Peel Sessions"),
    _again("BBC Sessions"),
    _again("Ao Vivo", "Caetano Veloso"),
    _again("En Vivo", "Juanes"),
    _again("Grandes Éxitos", "Shakira"),
    _again("ベスト", "Perfume"),
    _again("スーパーベスト", "Perfume"),
    _again("Original Album Classics"),
    _again("Audiotree Live"),
    _again("Christmas"),
    _again("A Very Christmas Album"),
    _again("Split"),
    _again("Split EP"),
    _again("Live at Leeds", "The Who"),
    _again("Caribou Live in Berlin"),
)

# Pairs that the rule joins and a listener would not: nothing that a service
# states tells them from "plain and remastered".
UNSETTLED_PAIRS: Final[tuple[Pair, ...]] = (
    Pair(
        "the remaster of another recording",
        Edition("Beethoven: 9 Symphonies", _KARAJAN, released="1963"),
        Edition("Beethoven: 9 Symphonies (Remastered)", _KARAJAN, released="2003"),
    ),
    Pair(
        "two bands with one name on two services",
        Edition("Bloom", ("Nirvana",)),
        _tidal("Bloom", ("Nirvana",)),
    ),
)


def _coded(title: str, artists: tuple[str, ...] = ("Caribou",), **said) -> Edition:
    return Edition(title, artists, **{"barcode": "880319463921"} | said)


def _apple(title: str, artist: str = "Caribou", **said) -> Edition:
    return _coded(title, (artist,), service="apple", **said)


BARCODE_PAIRS: Final[tuple[Pair, ...]] = (
    # ── one product ──────────────────────────────────────────────────────
    Pair("two services", _coded("Swim"), _apple("Swim"), joins=True),
    Pair(
        "a plain title and an edition of it",
        _coded("Swim"),
        _apple("Swim (Deluxe Version)"),
        joins=True,
    ),
    Pair(
        "named after its artist",
        _coded("Weezer", ("Weezer",)),
        _apple("Weezer", "Weezer"),
        joins=True,
    ),
    Pair(
        "a title that artists use again",
        _coded("Greatest Hits", ("Queen",)),
        _apple("Greatest Hits", "Queen"),
        joins=True,
    ),
    Pair(
        "two years",
        _coded("Swim", released="2010-04-20"),
        _apple("Swim", released="2009"),
        joins=True,
    ),
    Pair(
        "an EP that one service calls a single",
        _coded("Swim", format="single"),
        _apple("Swim - EP", format="ep"),
        joins=True,
    ),
    Pair(
        "a format that one service does not state",
        _coded("Swim"),
        _apple("Swim", format=None),
        joins=True,
    ),
    Pair(
        "a joint credit in one name",
        _coded("Lux Prima", _LUX),
        _apple("Lux Prima", "Karen O & Danger Mouse"),
        joins=True,
    ),
    Pair(
        "a compilation of many",
        _coded("Now 45", ("Various Artists",), format="compilation"),
        _apple("Now 45", "Various Artists", format="compilation"),
        joins=True,
    ),
    Pair(
        "a reissue on one service",
        _coded("Swim", released="2010"),
        _coded("Swim", released="2020"),
        joins=True,
    ),
    # ── two products ─────────────────────────────────────────────────────
    Pair("two titles", _coded("Swim"), _apple("Up in Flames")),
    Pair("two barcodes", _coded("Swim"), _apple("Swim", barcode="880319463938")),
    Pair("one barcode not known", _coded("Swim"), _apple("Swim", barcode=None)),
    Pair("no barcodes", _coded("Swim", barcode=None), _apple("Swim", barcode=None)),
    Pair("two artists", _coded("Bloom", ("Beach House",)), _apple("Bloom", "Lane 8")),
    Pair(
        "a joint name with another second artist",
        _apple("Lux Prima", "Karen O & Danger Mouse"),
        _coded("Lux Prima", ("Karen O & Yo-Yo Ma",)),
    ),
    Pair(
        "an artist and many",
        _coded("Now 45", ("Various Artists",)),
        _apple("Now 45", "Caribou"),
    ),
    Pair(
        "two acts with one name on one service",
        _coded("Bloom", ("Nirvana",), artist_id="one"),
        _coded("Bloom", ("Nirvana",), artist_id="other"),
    ),
    Pair(
        "a single under the barcode of its album",
        _coded("Swim"),
        _apple("Swim - Single", format="single"),
    ),
    Pair(
        "an EP under the barcode of a compilation",
        _coded("Swim", format="compilation"),
        _apple("Swim - EP", format="ep"),
    ),
)
"""Pairs of service albums with barcodes, and whether they are one product."""
