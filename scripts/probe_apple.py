#!/usr/bin/env python3
"""Ask Apple Music what its API tells about plays, hearts, playlists and albums.

``plays`` shows which kinds of play Apple lists as recently played. Play three
songs to the end by hand first, in this order: one from search, one from the
library, one from an own playlist. The command then reads
``/v1/me/recent/played/tracks`` twice, as mixd asks today (``types=songs``) and
with ``library-songs`` added. For each kind of play it prints whether Apple lists
it, and as which resource type.

``hearts`` shows where Apple tells that a song has a heart: in the favorites
playlist, in ``inFavorites``, or in the rating. Set the hearts by hand first. It
then asks before it rates one song, and removes that rating again. With
``--favorite`` it asks before it adds one song to the favorites, which only the
user can take back.

``playlists`` shows what happens to a playlist that mixd makes: when it can be read,
whether repeats and their order stay, what a song from another country does, and
whether an added song lands in the library. It picks its songs itself. It asks
before each write, which only the user can take back. There are at most four, and
one is sent a second time only if Apple refused it right after the first. All of
them go into one playlist, "mixd test, please delete". The ids go to the file that
``--state`` names. With ``--look`` it only reads, which is for an hour later and for
after the user deleted the playlist.

These three read the stored token. They never print a title, a name, a link, an id
or a token.

``albums`` shows how Apple describes an EP, a best-of, a single and so on, how it
credits two artists, and how long 25 and 100 albums take. It only reads, and only
the public catalogue, so it needs no sign-in. It prints the titles, artists and
barcodes of well-known records. With ``--user`` it sends that user's sign-in along,
in case the catalogue refuses without one.

No command writes to mixd's database.

Usage:
    uv run python scripts/probe_apple.py plays [--user <id>]
    uv run python scripts/probe_apple.py hearts [--read-only | --favorite] [--user <id>]
    uv run python scripts/probe_apple.py playlists --state <file> [--yes] [--user <id>]
    uv run python scripts/probe_apple.py playlists --look [--state <file>] [--user <id>]
    uv run python scripts/probe_apple.py albums [--album <id> ...] [--country us] [--user <id>]
"""

import asyncio
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from http import HTTPStatus
from itertools import groupby, pairwise
import logging
from pathlib import Path
import re
from time import monotonic, sleep
from typing import Annotated, Final, Literal, override

from attrs import define, evolve
import httpx2
from pydantic import BaseModel, Field, JsonValue, ValidationError
import typer

from src.config import setup_script_logger
from src.config.constants import BusinessLimits
from src.config.settings import settings
from src.domain.exceptions import ConnectorAuthRequiredError
from src.domain.matching.album_resolution import titles_agree
from src.domain.matching.text_normalization import comparison_key
from src.infrastructure.connectors._shared.connections import (
    load_required_access_token,
)
from src.infrastructure.connectors._shared.http_client import (
    got_no_answer,
    make_apple_client,
    parse_json_response,
)
from src.infrastructure.connectors._shared.json_api import first_json_api_error
from src.infrastructure.connectors._shared.token_storage import get_token_storage
from src.infrastructure.connectors.apple.auth import (
    AppleMusicDeveloperAuth,
    DeveloperTokenProvider,
)
from src.infrastructure.connectors.apple.client import (
    APPLE_SERVICE,
    PLAYLIST_TRACKS_LIMIT,
    RECENTLY_PLAYED_LIMIT,
)
from src.infrastructure.connectors.apple.error_classifier import MUT_HEADER
from src.infrastructure.connectors.apple.models import (
    AppleMusicBaseModel,
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
)

SONGS: Final = "songs"
BOTH: Final = "songs,library-songs"
MAX_PAGES: Final = 3
SHORTEST_TITLE: Final = 3

app = typer.Typer()

UserOption = Annotated[
    str,
    typer.Option(
        show_default=False,
        help="The mixd user_id whose Apple Music connection to read.",
    ),
]
DEFAULT_USER: Final = settings.cli.user_id or BusinessLimits.DEFAULT_USER_ID

type Failure = httpx2.HTTPStatusError | httpx2.RequestError | ValidationError
FAILURES: Final = (httpx2.HTTPStatusError, httpx2.RequestError, ValidationError)


def describe_failure(failure: Failure) -> str:
    """Why a request gave no usable answer, without its URL or its body."""
    if isinstance(failure, httpx2.HTTPStatusError):
        error = first_json_api_error(failure.response)
        code = (error and error.code) or "none"
        return f"Apple refused, HTTP {failure.response.status_code}, code {code}"
    if isinstance(failure, httpx2.RequestError):
        return f"no answer from Apple ({type(failure).__name__})"
    fields = {
        ".".join(part for part in error["loc"] if isinstance(part, str))
        for error in failure.errors()
    }
    return f"mixd can't read the answer, at {', '.join(sorted(fields))}"


async def _open(user: str) -> tuple[httpx2.AsyncClient, str] | None:
    """A client for Apple and the user's token. ``None`` without a sign-in."""
    try:
        user_token = await load_required_access_token(
            get_token_storage(), APPLE_SERVICE, user
        )
    except ConnectorAuthRequiredError as missing:
        print(missing)
        return None
    return _make_client(), user_token


def _make_client() -> httpx2.AsyncClient:
    """A client for Apple with mixd's own token, and no user's."""
    return make_apple_client(AppleMusicDeveloperAuth(DeveloperTokenProvider()))


# -------------------------------------------------------------------------
# PLAYS
# -------------------------------------------------------------------------


@define(frozen=True, slots=True)
class Finding:
    """What one answer says about one kind of play."""

    listed: Literal["yes", "no", "unclear"]
    detail: str = ""

    @override
    def __str__(self) -> str:
        return f"{self.listed}, {self.detail}" if self.detail else self.listed


def _kind_of(song: AppleMusicSong, starts: Mapping[str, str]) -> str | None:
    """The kind of play whose title this song has, if any."""
    title = comparison_key(song.attributes.name)
    return next(
        (kind for kind, start in starts.items() if title.startswith(start)), None
    )


def _has_catalog_id(song: AppleMusicSong) -> bool:
    play_params = song.attributes.play_params
    return song.id.isdigit() or bool(play_params and play_params.catalog_id)


def find_plays(
    songs: Sequence[AppleMusicSong], starts: Mapping[str, str]
) -> dict[str, Finding]:
    """Find each kind of play in one answer, newest entry first.

    A song behind an entry that has none of the titles is unclear: it can be an
    older play, or the entry in front is a song whose title was mistyped.
    """
    kinds = [_kind_of(song, starts) for song in songs]
    newest = kinds.index(None) if None in kinds else len(kinds)

    findings: dict[str, Finding] = {}
    for kind in starts:
        places = [place for place, found in enumerate(kinds) if found == kind]
        if not places:
            findings[kind] = Finding("no")
        elif places[0] >= newest:
            findings[kind] = Finding("unclear", f"at place {places[0] + 1}")
        else:
            entries = [songs[place] for place in places if place < newest]
            types = " and ".join(sorted({song.type for song in entries}))
            catalog = "yes" if any(map(_has_catalog_id, entries)) else "no"
            findings[kind] = Finding("yes", f"as {types}, catalogue id: {catalog}")
    return findings


async def read_feed(
    client: httpx2.AsyncClient, user_token: str, types: str
) -> list[AppleMusicSong]:
    """The newest entries that Apple lists for ``types``."""
    songs: list[AppleMusicSong] = []
    for _ in range(MAX_PAGES):
        response = await client.get(
            "/v1/me/recent/played/tracks",
            params={
                "types": types,
                "limit": RECENTLY_PLAYED_LIMIT,
                "offset": len(songs),
            },
            headers={MUT_HEADER: user_token},
        )
        _ = response.raise_for_status()
        page = AppleMusicRecentlyPlayedResponse.model_validate(
            parse_json_response(response)
        )
        songs.extend(page.data)
        if page.next is None:
            break
    return songs


async def _ask(
    client: httpx2.AsyncClient, user_token: str, types: str, starts: Mapping[str, str]
) -> dict[str, Finding] | None:
    """Print what Apple lists for ``types``. ``None`` when it gave no usable answer."""
    try:
        songs = await read_feed(client, user_token, types)
    except FAILURES as failure:
        print(f"types={types}: {describe_failure(failure)}")
        return None

    findings = find_plays(songs, starts)
    print(f"types={types}, {len(songs)} entries")
    for kind, finding in findings.items():
        print(f"  {kind:<9} {finding}")
    return findings


def conclude(
    songs: Mapping[str, Finding], both: Mapping[str, Finding]
) -> tuple[bool, list[str]]:
    """Whether the two answers settle the question, and what they say."""
    listed = {kind: (songs[kind].listed, both[kind].listed) for kind in songs}

    if unclear := [kind for kind, pair in listed.items() if "unclear" in pair]:
        return False, [
            f"No answer yet: a song that you did not name stands before {', '.join(unclear)}."
        ]
    if listed["search"] == ("no", "no"):
        return False, [
            "No answer yet: the song from search is missing, so the other two prove nothing."
        ]

    conclusions = {
        ("no", "yes"): "Listed only with library-songs",
        ("yes", "no"): "Listed only without library-songs",
        ("no", "no"): "Not listed at all",
    }
    lines = [
        f"{text}: {', '.join(kinds)}."
        for pair, text in conclusions.items()
        if (kinds := [kind for kind, found in listed.items() if found == pair])
    ]
    return True, lines or ["Nothing is lost: types=songs lists all three."]


async def probe(
    client: httpx2.AsyncClient, user_token: str, starts: Mapping[str, str]
) -> bool:
    """Ask both questions and print the answers. True when they settle it.

    ``starts`` gives the start of each song's title, normalized, by kind of play.
    """
    songs = await _ask(client, user_token, SONGS, starts)
    if songs is None:
        return False
    both = await _ask(client, user_token, BOTH, starts)
    if both is None:
        return False
    settled, lines = conclude(songs, both)
    print("\n".join(lines))
    return settled


async def _run(starts: Mapping[str, str], user: str) -> bool:
    opened = await _open(user)
    if opened is None:
        return False
    client, user_token = opened
    async with client:
        return await probe(client, user_token, starts)


@app.command()
def plays(
    search: str = typer.Option(prompt="Title of the song you played from search"),
    library: str = typer.Option(prompt="Title of the song you played from the library"),
    playlist: str = typer.Option(prompt="Title of the song you played from a playlist"),
    user: UserOption = DEFAULT_USER,
) -> None:
    """Show which of three plays Apple Music lists as recently played."""
    starts = {
        "search": comparison_key(search),
        "library": comparison_key(library),
        "playlist": comparison_key(playlist),
    }
    ordered = sorted(starts.values())
    if min(map(len, ordered)) < SHORTEST_TITLE or any(
        later.startswith(earlier) for earlier, later in pairwise(ordered)
    ):
        raise typer.BadParameter(
            "The titles need three letters each, and none may begin with another."
        )

    if not asyncio.run(_run(starts, user)):
        raise typer.Exit(1)


# -------------------------------------------------------------------------
# HEARTS
# -------------------------------------------------------------------------

NO: Final = "no"
YES: Final = "yes"
NOT_GIVEN: Final = "not given"
NO_ANSWER: Final = "no answer"
UNRATED: Final = "none"

LIBRARY_PLAYLISTS: Final = "/v1/me/library/playlists"
PLAYLIST_FLAGS: Final = ("canEdit", "hasCatalog", "isPublic")
SONG_LINK: Final = re.compile(
    r"https://music\.apple\.com/[a-z]{2}/"
    r"(?:song/(?:[^/?#]+/)?(?P<song>[0-9]+)/?(?:[?#].*)?"
    r"|album/[^?#]+\?(?:.*&)?i=(?P<in_album>[0-9]+)(?:[&#].*)?)"
)


def in_words(flag: JsonValue) -> str:
    """A yes-or-no value in words."""
    if not isinstance(flag, bool):
        return NOT_GIVEN
    return YES if flag else NO


class Resource(AppleMusicBaseModel):
    """Any resource of Apple Music, with every attribute that Apple sends."""

    id: str
    type: str = ""
    attributes: dict[str, JsonValue] = Field(default_factory=dict)
    relationships: dict[str, Listing] = Field(default_factory=dict)

    def flag(self, name: str) -> str:
        """A yes-or-no attribute in words."""
        return in_words(self.attributes.get(name))

    def text(self, name: str) -> str:
        """An attribute as text. Empty when Apple doesn't give it."""
        return str(self.attributes.get(name) or "")

    def linked(self, name: str) -> Listing:
        """The resources of a relationship. Empty when Apple sends none."""
        return self.relationships.get(name) or Listing()

    @property
    def play_params(self) -> dict[str, JsonValue]:
        value = self.attributes.get("playParams")
        return value if isinstance(value, dict) else {}

    @property
    def catalogue_ids(self) -> dict[str, str]:
        """Where a playlist entry names a catalogue song, by the song's id."""
        linked = self.relationships.get("catalog")
        ids = {
            song.id: "catalogue id in the catalog relationship"
            for song in (linked.data if linked else [])
        }
        if isinstance(own := self.play_params.get("catalogId"), str):
            ids[own] = "catalogue id in playParams"
        return ids

    @property
    def copies(self) -> list[str]:
        """The library ids of a catalogue song."""
        linked = self.relationships.get("library")
        return [copy.id for copy in linked.data] if linked else []

    @property
    def in_library(self) -> str:
        """Whether the user has a catalogue song in the library, in words."""
        if "library" not in self.relationships:
            return NOT_GIVEN
        return YES if self.copies else NO

    @property
    def title_and_artist(self) -> tuple[str, str]:
        return (
            comparison_key(str(self.attributes.get("name", ""))),
            comparison_key(str(self.attributes.get("artistName", ""))),
        )


class Listing(AppleMusicBaseModel):
    """One page of resources, or all pages joined."""

    data: list[Resource] = Field(default_factory=list)
    next: str | None = None
    meta: dict[str, JsonValue] = Field(default_factory=dict)
    pages: int = 1

    def named(self, name: str) -> list[Resource]:
        """The resources that have this name, in any case."""
        wanted = name.strip().casefold()
        return [
            resource
            for resource in self.data
            if str(resource.attributes.get("name", "")).strip().casefold() == wanted
        ]


@define(frozen=True, slots=True)
class Apple:
    """Apple Music, with one user's sign-in or with none.

    Each request runs to its end before the next step, so an interrupt at a
    prompt still leaves room for the request that removes the rating.
    """

    runner: asyncio.Runner
    client: httpx2.AsyncClient

    def send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json: Mapping[str, JsonValue] | None = None,
    ) -> httpx2.Response:
        """Send one request. A refusal raises."""
        response = self.runner.run(
            self.client.request(
                method,
                path,
                params=params,
                json=json,
            )
        )
        return response.raise_for_status()

    def page(self, path: str, params: Mapping[str, str | int]) -> Listing:
        """One page of a list."""
        return Listing.model_validate_json(
            self.send("GET", path, params=params).content
        )

    def read(
        self, path: str, params: Mapping[str, str | int], *, extend: str | None = None
    ) -> Listing:
        """All pages of a list. Without ``extend`` when Apple refuses that."""
        if extend is not None:
            try:
                return self.read(path, {**params, "extend": extend})
            except httpx2.HTTPStatusError as refusal:
                if refusal.response.status_code != HTTPStatus.BAD_REQUEST:
                    raise
                print(f"  extend={extend}: {describe_failure(refusal)}")

        found: list[Resource] = []
        pages = 0
        while True:
            page = self.page(path, {**params, "offset": len(found)})
            pages += 1
            found.extend(page.data)
            if page.next is None or not page.data:
                return Listing(data=found, meta=page.meta, pages=pages)

    def read_tracks(self, playlist_id: str, *, extend: str | None = None) -> Listing:
        """All entries of a library playlist, with the catalogue song of each."""
        return self.read(
            f"{LIBRARY_PLAYLISTS}/{playlist_id}/tracks",
            {"limit": PLAYLIST_TRACKS_LIMIT, "include": "catalog"},
            extend=extend,
        )


@contextmanager
def apple_music(user: str | None) -> Generator[Apple]:
    """Apple Music with the user's stored sign-in, or with none for no user.

    Ends the command when the user has no sign-in.
    """
    with asyncio.Runner() as runner:
        opened = runner.run(_open(user)) if user else (_make_client(), None)
        if opened is None:
            raise typer.Exit(1)
        client, user_token = opened
        if user_token:
            client.headers[MUT_HEADER] = user_token
        # The shared hooks log the URL of a refused request, which holds a song's id.
        client.event_hooks = {}
        try:
            yield Apple(runner, client)
        finally:
            runner.run(client.aclose())


def ask[T](what: str, request: Callable[[], T]) -> T | None:
    """The answer to a request. Prints the reason when there is none."""
    try:
        return request()
    except FAILURES as failure:
        print(f"  {what}: {describe_failure(failure)}")
        return None


def read_storefront(apple: Apple) -> str | None:
    """The country of the account. Prints why there is no answer."""
    storefront = ask("storefront", lambda: apple.read("/v1/me/storefront", {}).data)
    if storefront:
        return storefront[0].id
    print("Apple didn't name the country of the account, so nothing was asked.")
    return None


def song_id_of(link: str) -> str | None:
    """The catalogue id in a share link. ``None`` for an empty answer."""
    if not link.strip():
        return None
    found = SONG_LINK.fullmatch(link.strip())
    if found is None:
        raise typer.BadParameter("That is not an Apple Music link to one song.")
    return found["in_album"] or found["song"]


def _age(moment: JsonValue) -> str:
    try:
        then = datetime.fromisoformat(str(moment))
        recent = datetime.now(UTC) - then < timedelta(days=1)
    except TypeError, ValueError:
        return "unreadable"
    return "less than a day old" if recent else "older than a day"


def describe_entry(song_id: str, song: Resource | None, tracks: list[Resource]) -> str:
    """Where a playlist holds a song, and what the entry tells about it.

    Without the id, an entry with the same title and artist counts: Apple can hold
    a song under another catalogue id than the one in the link.
    """
    entries = [
        (place, track, source)
        for place, track in enumerate(tracks, 1)
        if (source := track.catalogue_ids.get(song_id))
    ] or [
        (place, track, "found by title, not by catalogue id")
        for place, track in enumerate(tracks, 1)
        if song and track.title_and_artist == song.title_and_artist
    ]
    if not entries:
        return NO
    place, track, source = entries[0]
    dates = [
        f"{name} {_age(value)}"
        for name, value in track.attributes.items()
        if "date" in name.lower() and name != "releaseDate"
    ]
    return ", ".join([
        f"place {place} of {len(tracks)}",
        track.type,
        source,
        *(dates or ["no date"]),
    ])


@define(frozen=True, slots=True)
class Signs:
    """What each place in Apple Music says about the heart of one song."""

    playlist: str
    favorite: str
    library: str
    library_favorite: str
    rating: str

    @override
    def __str__(self) -> str:
        return (
            f"playlist: {self.playlist}\n"
            f"     inFavorites: {self.favorite}; in the library: {self.library}; "
            f"inFavorites there: {self.library_favorite}; rating: {self.rating}"
        )

    def reason_to_refuse(self) -> str | None:
        """Why the probe must not write to this song, if it must not."""
        hearts = (self.playlist, self.favorite, self.library_favorite)
        if self.rating not in {UNRATED, NO_ANSWER}:
            return "it has a rating"
        if any(heart not in {NO, NOT_GIVEN, NO_ANSWER} for heart in hearts):
            return "it has a heart"
        if self.rating == NO_ANSWER or NO not in hearts:
            return "nothing says that it has no rating and no heart"
        return None


@define(frozen=True, slots=True)
class HeartProbe:
    """The questions about hearts, for songs that go by a letter."""

    apple: Apple
    storefront: str
    playlist_id: str | None
    song_ids: Mapping[str, str]

    def look(self, heading: str) -> dict[str, Signs]:
        """Ask about every song in every place, and print the answers.

        A song that Apple's catalogue doesn't have is left out.
        """
        print(f"\n{heading}")
        ids = ",".join(self.song_ids.values())
        tracks = self._tracks()
        songs = ask(
            "songs",
            lambda: self.apple.read(
                f"/v1/catalog/{self.storefront}/songs",
                {"ids": ids, "include": "library"},
                extend="inFavorites",
            ),
        )
        by_id = {song.id: song for song in songs.data} if songs else {}
        in_library = self._library_songs(list(by_id.values()))
        ratings = ask("ratings", self.read_ratings)

        signs: dict[str, Signs] = {}
        for letter, song_id in self.song_ids.items():
            song = by_id.get(song_id)
            if songs and not song:
                print(f"  {letter}  not in the catalogue of your country")
                continue
            signs[letter] = Signs(
                playlist=describe_entry(song_id, song, tracks.data)
                if tracks
                else NO_ANSWER,
                favorite=song.flag("inFavorites") if song else NO_ANSWER,
                library=song.in_library if song else NO_ANSWER,
                library_favorite=next(
                    (
                        in_library[copy].flag("inFavorites")
                        for copy in (song.copies if song else [])
                        if copy in in_library
                    ),
                    NOT_GIVEN,
                ),
                rating=NO_ANSWER
                if ratings is None
                else str(ratings.get(song_id, UNRATED)),
            )
            print(f"  {letter}  {signs[letter]}")
        return signs

    def _tracks(self) -> Listing | None:
        playlist_id = self.playlist_id
        if playlist_id is None:
            return None
        tracks = ask(
            "playlist tracks",
            lambda: self.apple.read_tracks(playlist_id, extend="dateAdded"),
        )
        if tracks:
            total = YES if "total" in tracks.meta else NO
            print(f"  playlist entries: {len(tracks.data)}, meta.total: {total}")
        return tracks

    def _library_songs(self, songs: Sequence[Resource]) -> dict[str, Resource]:
        """The user's own copies of the songs, by library id."""
        copies = [copy for song in songs for copy in song.copies]
        if not copies:
            return {}
        found = ask(
            "library songs",
            lambda: self.apple.read(
                "/v1/me/library/songs", {"ids": ",".join(copies)}, extend="inFavorites"
            ),
        )
        return {song.id: song for song in found.data} if found else {}

    def read_ratings(self) -> dict[str, JsonValue]:
        """The rating of each song that has one, by catalogue id.

        Apple's reference promises an empty list when no song has one. A 404 can
        only mean the same.
        """
        ids = ",".join(self.song_ids.values())
        try:
            ratings = self.apple.read("/v1/me/ratings/songs", {"ids": ids}).data
        except httpx2.HTTPStatusError as refusal:
            if refusal.response.status_code != HTTPStatus.NOT_FOUND:
                raise
            print(f"  ratings: {describe_failure(refusal)}, read as no rating")
            return {}
        return {
            rating.id: value
            for rating in ratings
            if (value := rating.attributes.get("value")) is not None
        }

    def try_rating(self, letter: str) -> bool:
        """Rate a song, look at it, and remove the rating whatever happens."""
        path = f"/v1/me/ratings/songs/{self.song_ids[letter]}"
        refused = False
        removed = False
        try:
            refused = not self._rate(path)
            if not refused:
                print(f"Close the Music app, open it again and look at {letter}.")
                _ = typer.confirm(f"Does {letter} show as a favorite?", default=None)
                _ = typer.confirm(
                    f"Is {letter} in the favorites playlist?", default=None
                )
                _ = self.look("With the rating")
        finally:
            if not refused:
                removed = self._remove_rating(path, letter)
        if refused:
            return False
        _ = self.look("After the removal")
        if typer.confirm(f"Does the app still show {letter} as a favorite?"):
            print(f"Take the heart of {letter} back in the app.")
        return removed

    def _rate(self, path: str) -> bool:
        """Set the rating. False when Apple surely didn't take it.

        Apple's reference names the type "ratings" and its example "rating".
        """
        for kind in ("rating", "ratings"):
            try:
                response = self.apple.send(
                    "PUT", path, json={"type": kind, "attributes": {"value": 1}}
                )
            except httpx2.HTTPStatusError as refusal:
                print(f"PUT, type {kind}: {describe_failure(refusal)}")
                if refusal.response.status_code != HTTPStatus.BAD_REQUEST:
                    return refusal.response.is_server_error
            except httpx2.RequestError as failure:
                print(f"PUT, type {kind}: {describe_failure(failure)}")
                return True
            else:
                print(f"PUT, type {kind}: HTTP {response.status_code}")
                return True
        return False

    def _remove_rating(self, path: str, letter: str) -> bool:
        response = ask("DELETE", lambda: self.apple.send("DELETE", path))
        if response:
            print(f"DELETE: HTTP {response.status_code}")
        ratings = ask("ratings", self.read_ratings)
        if ratings is not None and self.song_ids[letter] not in ratings:
            print(f"The rating of {letter} is gone.")
            return True
        print(
            f"The rating of {letter} may still be there. "
            f"Look at {letter} in the app and take its heart back."
        )
        return False

    def try_favorite(self, letter: str) -> bool:
        """Add a song to the favorites, and look at it."""
        response = ask(
            "POST",
            lambda: self.apple.send(
                "POST", "/v1/me/favorites", params={"ids[songs]": self.song_ids[letter]}
            ),
        )
        if response:
            print(f"POST: HTTP {response.status_code}")
            print(f"Close the Music app, open it again and look at {letter}.")
            _ = typer.confirm(f"Does {letter} show as a favorite?", default=None)
            _ = typer.confirm(f"Is {letter} in your library?", default=None)
        _ = self.look("After the favorites call")
        print(f"If {letter} has a heart now, take it back in the app.")
        return response is not None


def find_playlist(apple: Apple, name: str) -> str | None:
    """Print what marks the playlist of this name, and return its id."""
    listing = ask(
        "playlists",
        lambda: apple.read(LIBRARY_PLAYLISTS, {}, extend="trackTypes"),
    )
    if listing is None:
        return None
    named = listing.named(name)
    print(f"Playlists: {len(listing.data)}, with that name: {len(named)}")
    if len(named) != 1:
        return None

    [playlist] = named
    flags = [playlist.flag(flag) for flag in PLAYLIST_FLAGS]
    alike = sum(
        [other.flag(flag) for flag in PLAYLIST_FLAGS] == flags for other in listing.data
    )
    types = playlist.attributes.get("trackTypes")
    kinds = ", ".join(map(str, types)) if isinstance(types, list) else NOT_GIVEN
    for flag, value in zip(PLAYLIST_FLAGS, flags, strict=True):
        print(f"  {flag}: {value}")
    print(f"  other playlists with the same three: {alike - 1}")
    print(f"  trackTypes: {kinds}")
    print(f"  attributes: {', '.join(sorted(playlist.attributes))}")
    print(f"  playParams: {', '.join(sorted(playlist.play_params))}")
    return playlist.id


def probe_hearts(
    apple: Apple, playlist: str, song_ids: Mapping[str, str], *, favorite: bool
) -> bool:
    """Read everything, then offer the write for song D or E when it is there."""
    storefront = read_storefront(apple)
    if storefront is None:
        return False
    hearts_probe = HeartProbe(
        apple, storefront, find_playlist(apple, playlist), song_ids
    )
    signs = hearts_probe.look("Now")

    letter = "E" if favorite else "D"
    if letter not in song_ids:
        return True
    if letter not in signs:
        return False
    if reason := signs[letter].reason_to_refuse():
        print(f"\nNothing written to {letter}: {reason}.")
        return False

    question = (
        f"\nAdd {letter} to your favorites? Only you can take that back, in the app, "
        "and Apple may add the song to your library."
        if favorite
        else f"\nRate {letter} with 1? The probe removes the rating again."
    )
    if not typer.confirm(question):
        print("Nothing written.")
        return True
    if favorite:
        return hearts_probe.try_favorite(letter)
    return hearts_probe.try_rating(letter)


@app.command()
def hearts(
    *,
    read_only: Annotated[
        bool, typer.Option("--read-only", help="Ask about A, B and C, and stop there.")
    ] = False,
    favorite: Annotated[
        bool, typer.Option("--favorite", help="Add E to the favorites, not rate D.")
    ] = False,
    user: UserOption = DEFAULT_USER,
) -> None:
    """Show where Apple Music tells that a song has a heart."""
    if read_only and favorite:
        raise typer.BadParameter("--favorite writes, so it can't be --read-only.")

    playlist: str = typer.prompt("Name of your favorites playlist, as the app shows it")
    answers: dict[str, str | None] = {
        letter: typer.prompt(
            f"Link to song {letter} (Enter to leave it out)",
            default="",
            show_default=False,
            value_proc=song_id_of,
        )
        for letter in "ABC"
    }
    if not read_only:
        letter = "E" if favorite else "D"
        answers[letter] = typer.prompt(f"Link to song {letter}", value_proc=song_id_of)
    song_ids = {letter: song_id for letter, song_id in answers.items() if song_id}
    if not song_ids or len(set(song_ids.values())) < len(song_ids):
        raise typer.BadParameter("Give at least one song, and no song twice.")

    print("\nCopy from here on. It holds no title, name, link, id or token.")
    with apple_music(user) as apple:
        done = probe_hearts(apple, playlist, song_ids, favorite=favorite)
    if not done:
        raise typer.Exit(1)


# -------------------------------------------------------------------------
# PLAYLISTS
# -------------------------------------------------------------------------

PROBE_PLAYLIST: Final = "mixd test, please delete"
PROBE_DESCRIPTION: Final = "Made by mixd to see how Apple Music handles a playlist."
FAVORITES: Final = "Favorite Songs"
# Countries whose charts hold songs that other countries don't have.
ABROAD: Final = ("jp", "in", "kr", "br", "tr", "id")
# A guess: Apple documents no web address for a library playlist.
WEB_ADDRESS: Final = "https://music.apple.com/library/playlist/{id}"
# When to read again after a write, in seconds. The last one is the limit.
MOMENTS: Final = (1, 2, 4, 8, 16, 32, 64, 128, 256, 300)
MANY: Final = 100

AS_BEFORE: Final = "as before"
GIVEN: Final = "given"
MOVED: Final = "moved"

type Agrees = Callable[[str], bool]
type Answer = Literal["taken", "refused", "unclear"]


class Charts(AppleMusicBaseModel):
    """The most played songs of a country."""

    results: dict[str, list[Listing]] = Field(default_factory=dict)

    @property
    def songs(self) -> list[Resource]:
        return [song for chart in self.results.get("songs", []) for song in chart.data]


class ProbeState(BaseModel):
    """What a later look needs. It holds ids, so it is a file and never printed."""

    playlist: str = PROBE_PLAYLIST
    storefront: str = ""
    song_ids: dict[str, str] = Field(default_factory=dict)
    playlist_id: str | None = None
    address_to_try: str | None = None

    def save(self, path: Path) -> None:
        _ = path.write_text(self.model_dump_json(indent=2))


@define(frozen=True, slots=True)
class PlaylistLook:
    """What Apple shows at one moment: in words, and what the next step goes by."""

    facts: Mapping[str, str]
    listed: int | None
    readable: bool
    letters: Sequence[str] | None
    in_library: str
    change: str
    modified: JsonValue


class RefusedError(Exception):
    """Why the probe must not write."""


def attempt[T](request: Callable[[], T]) -> T | str:
    """The answer to a request, or why there is none."""
    try:
        return request()
    except FAILURES as failure:
        return describe_failure(failure)


def catalogue_songs(
    apple: Apple, storefront: str, params: Mapping[str, str]
) -> list[Resource]:
    """The songs that a country has. A 404 means that it has none of them."""
    try:
        return apple.page(f"/v1/catalog/{storefront}/songs", params).data
    except httpx2.HTTPStatusError as refusal:
        if refusal.response.status_code != HTTPStatus.NOT_FOUND:
            raise
        return []


def with_library(
    apple: Apple, storefront: str, song_ids: Sequence[str]
) -> list[Resource]:
    """Catalogue songs that say whether they are in the library."""
    if not song_ids:
        return []
    return catalogue_songs(
        apple, storefront, {"ids": ",".join(song_ids), "include": "library"}
    )


def read_chart(apple: Apple, country: str) -> list[Resource]:
    """The most played songs of a country."""
    response = apple.send(
        "GET", f"/v1/catalog/{country}/charts", params={"types": "songs"}
    )
    return Charts.model_validate_json(response.content).songs


def pick_songs(apple: Apple, storefront: str, favorites: str) -> dict[str, Resource]:
    """Choose the four songs, by letter.

    Raises:
        RefusedError: If something says that the probe must not write, or if nothing
            says that it may.
    """
    playlists = ask("playlists", lambda: apple.read(LIBRARY_PLAYLISTS, {}))
    if playlists is None:
        raise RefusedError("Apple doesn't say which playlists there are")
    if playlists.named(PROBE_PLAYLIST):
        raise RefusedError("a playlist with the probe's name exists")

    first, second = _pick_owned(apple, storefront, playlists, favorites)
    taken = {first.title_and_artist, second.title_and_artist}
    new = _pick_new(apple, storefront, taken)
    foreign = _pick_foreign(apple, storefront)
    print("A: a song from the chart, not in the library")
    print("B and C: favorites, in the library")
    print("X: a song from another country's chart that yours doesn't have")
    return {"A": new, "B": first, "C": second, "X": foreign}


def _pick_owned(
    apple: Apple, storefront: str, playlists: Listing, favorites: str
) -> tuple[Resource, Resource]:
    """Two favorites that are in the library, with different titles."""
    named = [
        playlist
        for playlist in playlists.named(favorites)
        if playlist.flag("canEdit") == NO and playlist.flag("hasCatalog") != YES
    ]
    if len(named) != 1:
        raise RefusedError(
            f"{len(named)} favorites playlists have the name that --favorites gives"
        )

    def read_favorites() -> list[Resource]:
        entries = apple.page(
            f"{LIBRARY_PLAYLISTS}/{named[0].id}/tracks",
            {"limit": PLAYLIST_TRACKS_LIMIT},
        ).data
        ids = [song_id for entry in entries for song_id in entry.catalogue_ids]
        return with_library(apple, storefront, ids)

    hearted = ask("favorites", read_favorites)
    by_title = {
        song.title_and_artist: song
        for song in hearted or []
        if song.in_library == YES and song.play_params
    }
    match list(by_title.values()):
        case [first, second, *_]:
            return first, second
        case _:
            raise RefusedError(
                "two favorites that are surely in the library weren't found"
            )


def _pick_new(apple: Apple, storefront: str, taken: set[tuple[str, str]]) -> Resource:
    """A song of the country's chart that is surely not in the library."""
    songs = ask(
        "chart",
        lambda: with_library(
            apple, storefront, [song.id for song in read_chart(apple, storefront)]
        ),
    )
    if not songs or all(song.in_library == NOT_GIVEN for song in songs):
        raise RefusedError("Apple doesn't say whether a song is in the library")
    for song in songs:
        if (
            song.in_library == NO
            and song.play_params
            and song.title_and_artist not in taken
        ):
            return song
    raise RefusedError("every song of the chart may be in the library already")


def _pick_foreign(apple: Apple, storefront: str) -> Resource:
    """A song that the country has neither itself nor under another id.

    With another id Apple could put that one into the playlist, and so a second new
    song into the library.
    """

    def missing_from(country: str) -> Resource | None:
        chart = read_chart(apple, country)
        if not chart:
            return None
        ids = ",".join(song.id for song in chart)
        here = {song.id for song in catalogue_songs(apple, storefront, {"ids": ids})}
        return next(
            (
                song
                for song in chart
                if song.id not in here
                and not catalogue_songs(
                    apple, storefront, {"filter[equivalents]": song.id}
                )
            ),
            None,
        )

    for country in ABROAD:
        if country != storefront and (
            song := ask("chart of another country", partial(missing_from, country))
        ):
            return song
    raise RefusedError("no song was found that your country surely doesn't have")


@define(slots=True)
class PlaylistProbe:
    """One playlist at Apple, and the songs that go into it by letter."""

    apple: Apple
    songs: Mapping[str, Resource]
    state: ProbeState
    state_path: Path | None
    # The songs that the playlist shows, and when Apple says that it changed.
    letters: Sequence[str] = ()
    modified: JsonValue = None

    def adopt(self, playlist_id: str) -> None:
        """Keep the playlist's id for this run and for a later look."""
        self.state = self.state.model_copy(
            update={
                "playlist_id": playlist_id,
                "address_to_try": WEB_ADDRESS.format(id=playlist_id),
            }
        )
        if self.state_path is not None:
            self.state.save(self.state_path)

    # Reading

    def look(self) -> PlaylistLook:
        """Read the playlist in each way that Apple offers."""
        facts: dict[str, str] = {}
        listing = attempt(lambda: self.apple.read(LIBRARY_PLAYLISTS, {}))
        if isinstance(listing, str):
            named, listed = [], None
            facts["in the list"] = listing
        else:
            named = listing.named(PROBE_PLAYLIST)
            listed = len(named)
            facts["in the list"] = {0: NO, 1: YES}.get(listed, f"{listed} times")
        if self.state.playlist_id is None and listed == 1:
            self.adopt(named[0].id)

        letters = None
        found: list[Resource] = []
        playlist_id = self.state.playlist_id
        if playlist_id is None:
            facts["by its id"] = "not asked, the id is unknown"
        else:
            path = f"{LIBRARY_PLAYLISTS}/{playlist_id}"
            by_id = attempt(lambda: self.apple.page(path, {}).data)
            if isinstance(by_id, str):
                facts["by its id"] = by_id
            else:
                found = by_id
                facts["by its id"] = YES if found else "an empty answer"
            tracks = attempt(lambda: self.apple.read_tracks(playlist_id))
            if isinstance(tracks, str):
                facts["songs"] = tracks
            else:
                entries = [self._name_entry(track) for track in tracks.data]
                letters = [letter for letter, _ in entries]
                facts["songs"] = _describe_entries(entries, tracks)

        modified = None
        change = NOT_GIVEN
        for playlist in [*found, *named][:1]:
            modified = playlist.attributes.get("lastModifiedDate")
            change = self._describe_change(modified)
            facts["canEdit"] = playlist.flag("canEdit")
            facts["attributes"] = ", ".join(sorted(playlist.attributes))
            facts["lastModifiedDate"] = change

        in_library = NOT_GIVEN
        if "A" in self.songs:
            in_library = facts["A in the library"] = self._is_new_song_in_library()
        return PlaylistLook(
            facts=facts,
            listed=listed,
            readable=bool(found),
            letters=letters,
            in_library=in_library,
            change=change,
            modified=modified,
        )

    def _name_entry(self, track: Resource) -> tuple[str, str]:
        """The letter of an entry, and what is odd about its id."""
        for letter, song in self.songs.items():
            if song.id in track.catalogue_ids:
                return letter, ""
        note = "another id" if track.catalogue_ids else "no catalogue id"
        for letter, song in self.songs.items():
            if song.attributes and song.title_and_artist == track.title_and_artist:
                return letter, note
        return "?", note

    def _describe_change(self, modified: JsonValue) -> str:
        if modified is None:
            return NOT_GIVEN
        if self.modified is None:
            return GIVEN
        return AS_BEFORE if modified == self.modified else MOVED

    def _is_new_song_in_library(self) -> str:
        song_ids = [self.songs["A"].id]
        found = attempt(
            lambda: with_library(self.apple, self.state.storefront, song_ids)
        )
        if isinstance(found, str):
            return found
        return found[0].in_library if found else NOT_GIVEN

    def watch(self, done: Callable[[PlaylistLook], bool]) -> PlaylistLook:
        """Read again and again until all is there, and print each change."""
        start = monotonic()
        moments = iter(MOMENTS)
        shown: dict[str, str] = {}
        letters: Sequence[str] | None = None
        while True:
            moment = next(moments)
            sleep(max(0.0, start + moment - monotonic()))
            look = self.look()
            if look.letters is not None:
                letters = look.letters
            changes = {
                name: fact
                for name, fact in look.facts.items()
                if shown.get(name) != fact
            }
            if changes:
                print(f"  after {round(monotonic() - start)} s")
                print_facts(changes)
            shown |= changes
            finished = done(look)
            if finished or moment == MOMENTS[-1]:
                break
        if not finished:
            print("  The time is up, and not everything has shown.")
        self.modified = look.modified or self.modified
        return evolve(look, letters=letters)

    # Writing

    def _post(self, path: str, body: Mapping[str, JsonValue]) -> tuple[Answer, bytes]:
        """Send a write once. Without an answer it can have worked."""
        try:
            response = self.apple.send("POST", path, json=body)
        except (httpx2.HTTPStatusError, httpx2.RequestError) as failure:
            print(f"  {describe_failure(failure)}")
            if not got_no_answer(failure):
                return "refused", b""
            print("  Apple can have done it. It isn't sent again. What is there:")
            return "unclear", b""
        body_words = "with a body" if response.content else "without a body"
        print(f"  HTTP {response.status_code}, {body_words}")
        return "taken", response.content

    def create(self) -> Answer:
        """W1: make the empty playlist."""
        answer, content = self._post(
            LIBRARY_PLAYLISTS,
            {"attributes": {"name": PROBE_PLAYLIST, "description": PROBE_DESCRIPTION}},
        )
        if answer == "taken":
            made = ask("answer", lambda: Listing.model_validate_json(content).data)
            if made:
                [playlist, *_] = made
                print(f"  attributes: {', '.join(sorted(playlist.attributes))}")
                self.adopt(playlist.id)
            else:
                print("  The answer names no playlist.")
        return answer

    def append(
        self,
        letters: Sequence[str],
        done: Callable[[PlaylistLook], bool] = lambda _look: True,
    ) -> Answer:
        """Add songs, and watch until as many are there and ``done`` agrees."""
        songs: list[JsonValue] = [
            {"id": self.songs[letter].id, "type": "songs"} for letter in letters
        ]
        answer, _ = self._post(
            f"{LIBRARY_PLAYLISTS}/{self.state.playlist_id}/tracks", {"data": songs}
        )
        before = len(self.letters)
        look = self.watch(
            lambda look: len(look.letters or ()) >= before + len(letters) and done(look)
        )
        if look.letters is None:
            print("  Apple didn't say which songs the playlist has.")
            return "refused" if answer == "refused" else "unclear"
        grown = len(look.letters) - before
        self.letters = look.letters
        if grown > 0:
            print(f"  {grown} of {len(letters)} songs are there.")
            return "taken"
        print("  No new song is there.")
        return "refused" if answer == "refused" else "unclear"


def print_facts(facts: Mapping[str, str]) -> None:
    """Each fact on its line."""
    for name, fact in facts.items():
        print(f"    {name}: {fact}")


def _describe_entries(entries: Sequence[tuple[str, str]], tracks: Listing) -> str:
    """The entries in order. The same one several times in a row is said once."""
    if not entries:
        return "an empty list"
    runs = [(entry, len(list(run))) for entry, run in groupby(entries)]
    names = [
        f"{letter}{f' ({note})' if note else ''}{f' x{times}' if times > 1 else ''}"
        for (letter, note), times in runs
    ]
    total = tracks.meta.get("total")
    total_words = total if isinstance(total, int) else NOT_GIVEN
    return (
        f"{', '.join(names)}; entries: {len(entries)}, "
        f"pages: {tracks.pages}, meta.total: {total_words}"
    )


def write_playlist(probe: PlaylistProbe, agrees: Agrees) -> bool:
    """W2 to W4, after the playlist was made. True when all questions got an answer."""
    if probe.state.playlist_id is None:
        look = probe.watch(
            lambda look: look.listed == 1 and look.in_library in {YES, NO}
        )
    else:
        # mixd adds songs right after a create, so W2 follows after one look.
        look = probe.watch(lambda _look: True)
    if probe.state.playlist_id is None:
        print("The playlist isn't there yet, so nothing goes into it.")
        return False
    if look.in_library != NO:
        print("Nothing says any more that A isn't in the library, so W2 is left out.")
        return False

    if not agrees(
        "W2: Add B, A and B again to that playlist? Apple may put A into your library."
    ):
        return True
    add_first = partial(
        probe.append,
        "BAB",
        lambda look: look.in_library == YES and look.change != AS_BEFORE,
    )
    answer = add_first()
    if answer == "refused":
        if not agrees("W2 again: Apple took none of them so soon. Add B, A and B now?"):
            return True
        answer = add_first()
    if answer != "taken":
        print("Without these songs the next write would answer nothing.")
        return False
    repeats_stay = probe.letters.count("B") == 2
    first_count = probe.letters.count("A")

    if not agrees("W3: Add A again, X and C to that playlist?"):
        return True
    answer = probe.append("AXC")
    repeats_stay = repeats_stay and probe.letters.count("A") > first_count
    if answer == "unclear":
        print("Nobody knows what became of W3, so W4 is left out.")
        return False
    if answer == "refused":
        if not agrees("W4: Add A again and C, without X, to that playlist?"):
            return True
        return probe.append("AC") == "taken"
    if "?" in probe.letters:
        print("Some entries name none of the songs, so W4 is left out.")
        return False
    if not repeats_stay:
        print("Repeats don't stay, so there is no W4.")
        return True
    if not agrees(f"W4: Add A {MANY} times to that playlist? It brings no new song."):
        return True
    return probe.append("A" * MANY) == "taken"


def probe_playlists(
    apple: Apple, favorites: str, state_path: Path, agrees: Agrees
) -> bool:
    """Pick the songs, then write and watch as long as the user agrees."""
    storefront = read_storefront(apple)
    if storefront is None:
        return False
    try:
        songs = pick_songs(apple, storefront, favorites)
    except RefusedError as reason:
        print(f"Nothing written: {reason}.")
        return False
    if not agrees("W1: Make an empty playlist in your Apple Music library?"):
        return True

    song_ids = {letter: song.id for letter, song in songs.items()}
    state = ProbeState(storefront=storefront, song_ids=song_ids)
    # The file is there before the playlist, so a second run can't make a second one.
    state_path.touch(mode=0o600, exist_ok=False)
    state.save(state_path)
    probe = PlaylistProbe(apple, songs, state, state_path)
    if probe.create() == "refused":
        print("No playlist was made.")
        state_path.unlink()
        return False
    try:
        return write_playlist(probe, agrees)
    finally:
        if probe.state.playlist_id is None:
            print(
                "Apple can still show it later. Run this with --look and the same "
                "--state in an hour. If it is there, delete it in the app."
            )
        else:
            print_steps(probe.letters)


def print_steps(letters: Sequence[str]) -> None:
    """What only the user can do now."""
    print(
        "\nNow you, in this order:\n"
        '1. Say how "Add songs to library when adding to playlists" is set in the '
        "Music app.\n"
        "2. Open the address_to_try of the state file, and say whether it opens the "
        "playlist.\n"
        "3. After an hour, run this with --look and the same --state. Only then does "
        'a "no" for the library count.'
    )
    if "A" in letters:
        print(
            f"4. A is song {letters.index('A') + 1} of the playlist. Take it out of "
            "your library if it is there."
        )
    print(
        "Last, delete the playlist in the app. The state file has its name. Then run "
        "this with --look once more."
    )


def look_again(apple: Apple, state_path: Path | None) -> bool:
    """Read the playlist and the library once. True when Apple listed the playlists."""
    state = read_state(state_path) if state_path else ProbeState()
    ids = list(state.song_ids.values())
    found = ask("songs", lambda: with_library(apple, state.storefront, ids)) or []
    known = {song.id: song for song in found}
    songs = {
        letter: known.get(song_id, Resource(id=song_id))
        for letter, song_id in state.song_ids.items()
    }
    look = PlaylistProbe(apple, songs, state, state_path).look()
    print_facts(look.facts)
    if state_path is None:
        print(
            "Whether A is in the library, which song is which, and what a deleted "
            "playlist answers: that needs --state with the file of the first run."
        )
    return look.listed is not None


def read_state(path: Path) -> ProbeState:
    """The file that an earlier run wrote."""
    try:
        return ProbeState.model_validate_json(path.read_bytes())
    except OSError, ValidationError:
        raise typer.BadParameter("The state file can't be read.") from None


def _agrees(question: str) -> bool:
    """Ask before a write. No answer at all is a no."""
    try:
        agreed = typer.confirm(_with_warning(question))
    except typer.Abort:
        agreed = False
        print()
    if not agreed:
        print("No more is written.")
    return agreed


def _agrees_to_all(question: str) -> bool:
    print(f"{_with_warning(question)} yes, by --yes")
    return True


def _with_warning(question: str) -> str:
    return f"\n{question} Only you can take that back, in the app."


@app.command()
def playlists(
    *,
    state: Annotated[
        Path | None,
        typer.Option(help="The file for the ids. A run makes it, --look reads it."),
    ] = None,
    look: Annotated[
        bool, typer.Option("--look", help="Only read the playlist of an earlier run.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="Answer yes to every question.")
    ] = False,
    favorites: Annotated[
        str, typer.Option(help="The name of your favorites playlist.")
    ] = FAVORITES,
    user: UserOption = DEFAULT_USER,
) -> None:
    """Show what Apple Music does with a playlist that mixd makes."""
    if look:
        with apple_music(user) as apple:
            done = look_again(apple, state)
    else:
        if state is None:
            raise typer.BadParameter("--state has to name a file for the ids.")
        if state.exists():
            raise typer.BadParameter(
                "The state file is there, so an earlier run may have made the "
                "playlist. Use --look."
            )
        if not state.absolute().parent.is_dir():
            raise typer.BadParameter("The folder of the state file isn't there.")
        with apple_music(user) as apple:
            done = probe_playlists(
                apple, favorites, state, _agrees_to_all if yes else _agrees
            )
    if not done:
        raise typer.Exit(1)


# -------------------------------------------------------------------------
# ALBUMS
# -------------------------------------------------------------------------

SEARCH_LIMIT: Final = 25
# How many albums mixd reads at once, and the most that Apple takes.
CHUNK: Final = 25
LARGEST_CHUNK: Final = 100
# Apple has no album with this id.
UNKNOWN_ID: Final = "1"
NOTHING: Final = "none"
TITLE_ENDING: Final = re.compile(r"\s-\s([^-]+)$")


class AlbumSearch(AppleMusicBaseModel):
    """The answer to a search. Without a hit it has no albums."""

    results: dict[str, Listing] = Field(default_factory=dict)


@define(frozen=True, slots=True)
class Sample:
    """A well-known record that stands for a kind of album."""

    kind: str
    artist: str
    title: str
    # How many songs the record has to have to stand for its kind.
    songs: int | None = None

    def pick(self, albums: Sequence[Resource]) -> Resource | None:
        """The album of a search that is this record, or comes closest to it."""
        artist, title = comparison_key(self.artist), comparison_key(self.title)
        return min(
            (
                album
                for album in albums
                if artist in comparison_key(album.text("artistName"))
                and title in comparison_key(album.text("name"))
            ),
            key=lambda album: (
                self.songs is not None
                and album.attributes.get("trackCount") != self.songs,
                not titles_agree(album.text("name"), self.title),
            ),
            default=None,
        )


SAMPLES: Final = (
    Sample("EP", "boygenius", "boygenius"),
    Sample("EP", "Alice in Chains", "Jar of Flies"),
    Sample("best-of", "ABBA", "Gold"),
    Sample("best-of", "Queen", "Greatest Hits"),
    Sample(
        "sampler", "Various Artists", "Guardians of the Galaxy: Awesome Mix, Vol. 1"
    ),
    Sample("sampler", "Various Artists", "Pulp Fiction"),
    Sample("one long song", "The Necks", "Drive By", songs=1),
    Sample("one long song", "Edge of Sanity", "Crimson", songs=1),
    Sample("single, two songs", "The Beatles", "Now and Then", songs=2),
    Sample("single, two songs", "Radiohead", "Supercollider / The Butcher", songs=2),
    Sample("single, one song", "Adele", "Easy On Me", songs=1),
    Sample("LP", "Fleetwood Mac", "Rumours"),
    Sample("LP", "Radiohead", "OK Computer"),
    Sample("A & B", "Danger Mouse", "Lux Prima"),
    Sample("A & B", "Robert Plant", "Raising Sand"),
    Sample("& in one act's name", "Simon & Garfunkel", "Bridge Over Troubled Water"),
    Sample("feat.", "Mark Ronson", "Uptown Funk"),
    Sample("feat.", "Gotye", "Somebody That I Used to Know"),
)


@define(frozen=True, slots=True)
class AlbumsAnswer:
    """The albums of one request, and what the request cost."""

    albums: Sequence[Resource]
    seconds: float
    size: int
    cached: bool | None

    @override
    def __str__(self) -> str:
        songs = sum(len(album.linked("tracks").data) for album in self.albums)
        unfinished = sum(bool(album.linked("tracks").next) for album in self.albums)
        return (
            f"{len(self.albums)} albums with {songs} songs and videos, "
            f"{self.seconds:.1f} s, {self.size / 1024:.0f} KB unpacked, "
            f"albums with more songs on a next page: {unfinished}, "
            f"from Apple's cache: {in_words(self.cached)}"
        )


def read_albums(apple: Apple, country: str, ids: Sequence[str]) -> AlbumsAnswer:
    """Albums by id, as mixd asks for them."""
    start = monotonic()
    response = apple.send(
        "GET",
        f"/v1/catalog/{country}/albums",
        params={"ids": ",".join(ids), "include": "artists"},
    )
    seconds = monotonic() - start
    cache = response.headers.get("x-cache")
    return AlbumsAnswer(
        albums=Listing.model_validate_json(response.content).data,
        seconds=seconds,
        size=len(response.content),
        cached=None if cache is None else "HIT" in cache.upper(),
    )


def search_albums(apple: Apple, country: str, term: str) -> list[Resource]:
    """The first albums that Apple's catalogue finds."""
    response = apple.send(
        "GET",
        f"/v1/catalog/{country}/search",
        params={"term": term, "types": "albums", "limit": SEARCH_LIMIT},
    )
    results = AlbumSearch.model_validate_json(response.content).results
    return results.get("albums", Listing()).data


def relate(artist: str, credit: str) -> str:
    """How an artist's name relates to the credit, by the rule for artist ids."""
    name, whole = (" ".join(text.split()).casefold() for text in (artist, credit))
    if not name:
        return "no name given"
    if name == whole:
        return "same"
    found = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", whole)
    return "part of it" if found else NOTHING


def describe_album(album: Resource) -> dict[str, str]:
    """What tells the kind of an album, and whose it is."""
    credit, barcode = album.text("artistName"), album.text("upc")
    ending = TITLE_ENDING.search(album.text("name"))
    tracks = album.linked("tracks").data
    songs = sum(track.type == SONGS for track in tracks)
    artists = [artist.text("name") for artist in album.linked("artists").data]
    related = "; ".join(f"{name or '?'} ({relate(name, credit)})" for name in artists)
    return {
        "isSingle": album.flag("isSingle"),
        "isCompilation": album.flag("isCompilation"),
        "ending of the title": ending[1] if ending else NOTHING,
        "songs": f"{songs}, others: {len(tracks) - songs}, "
        f"trackCount: {album.text('trackCount') or NOT_GIVEN}",
        "barcode": f"{len(barcode)} characters, {barcode}" if barcode else NOT_GIVEN,
        "artists": f"{len(artists)}: {related}" if artists else NOTHING,
    }


def print_album(kind: str, album: Resource) -> None:
    """One album under the kind that it stands for."""
    print(f'\n{kind}: "{album.text("name")}", credit "{album.text("artistName")}"')
    print_facts(describe_album(album))


def find_samples(apple: Apple, country: str) -> tuple[dict[Sample, str], list[str]]:
    """The id of each record that Apple has, and of all albums that it found."""
    samples: dict[Sample, str] = {}
    ids: dict[str, None] = {}
    for sample in SAMPLES:
        term = f"{sample.artist} {sample.title}"
        albums = ask(term, partial(search_albums, apple, country, term))
        if albums is None:
            continue
        ids |= dict.fromkeys(album.id for album in albums)
        if album := sample.pick(albums):
            samples[sample] = album.id
        else:
            print(f"  {term}: not among the {len(albums)} albums that Apple found")
    return samples, list(ids)


def conclude_sign_in(cached: Sequence[bool | None]) -> str:
    """Whether the catalogue answers without a user's sign-in.

    ``cached`` says of each answer whether it came from Apple's cache. Only one that
    didn't is a proof: the cache answers a request that Apple itself refuses.
    """
    if not cached:
        return "The catalogue gave no album without a sign-in. Try it with --user."
    if False in cached:
        return "The catalogue answers without a sign-in."
    return (
        "The catalogue answered without a sign-in, but maybe only from Apple's cache, "
        "so this proves nothing."
    )


def probe_albums(
    apple: Apple, country: str, given: Sequence[str], *, signed_in: bool
) -> bool:
    """Read the samples, then measure. True when Apple described the samples."""
    print(f"Searching the catalogue of {country}")
    samples, ids = find_samples(apple, country)
    cached: list[bool | None] = []

    def read(what: str, wanted: Sequence[str]) -> dict[str, Resource] | None:
        answer = ask(what, lambda: read_albums(apple, country, wanted))
        if answer is None:
            return None
        print(f"  {what}: {answer}")
        cached.append(answer.cached)
        return {album.id: album for album in answer.albums}

    described: dict[str, Resource] = {}
    if samples:
        described = read("the samples", list(samples.values())) or {}
    for sample, album_id in samples.items():
        if album := described.get(album_id):
            wanted = f", {sample.songs} expected" if sample.songs else ""
            print_album(f"{sample.kind}{wanted}", album)
        elif described:
            print(f"\n{sample.kind}: the search finds {album_id}, a read by id doesn't")

    print("\nBy id")
    for album_id in given:
        found = read(album_id, [album_id])
        if found is None:
            continue
        if album := found.get(album_id):
            print_album("given", album)
        else:
            print(f"  {album_id}: Apple doesn't have it")
    if samples:
        known = next(iter(samples.values()))
        both = read("a known and an unknown id", [known, UNKNOWN_ID])
        if both is not None:
            print(f"  the known one is there: {in_words(known in both)}")

    print("\nTime and size")
    # From both ends, so that the second request asks for other albums than the first.
    for count, batch in (
        (CHUNK, ids[:CHUNK]),
        (LARGEST_CHUNK, ids[-LARGEST_CHUNK:]),
    ):
        if len(batch) == count:
            _ = read(f"{count} albums", batch)
        else:
            print(f"  {count} albums: the searches gave only {len(batch)}")

    if not signed_in:
        print(f"\n{conclude_sign_in(cached)}")
    return bool(described)


@app.command()
def albums(
    *,
    album: Annotated[
        list[str] | None,
        typer.Option(help="The Apple id of one more public album. Can be repeated."),
    ] = None,
    country: Annotated[
        str, typer.Option(help="The country whose catalogue to read.")
    ] = "us",
    user: Annotated[
        str | None,
        typer.Option(help="Send the sign-in of this mixd user_id along."),
    ] = None,
) -> None:
    """Show how Apple Music describes albums, and what reading them costs."""
    with apple_music(user) as apple:
        done = probe_albums(apple, country, album or [], signed_in=user is not None)
    if not done:
        raise typer.Exit(1)


if __name__ == "__main__":
    setup_script_logger("probe_apple")
    # Debug lines would bury the answer.
    logging.getLogger().setLevel(logging.WARNING)
    app()
