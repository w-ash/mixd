#!/usr/bin/env python3
"""Ask Apple Music what its API tells about plays and hearts.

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

Both read the stored token and write nothing to mixd's database. They never print
a title, a name, a link, an id or a token.

Usage:
    uv run python scripts/probe_apple.py plays [--user <id>]
    uv run python scripts/probe_apple.py hearts [--read-only | --favorite] [--user <id>]
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from itertools import pairwise
import logging
import re
from typing import Annotated, Final, Literal, override

from attrs import define
import httpx2
from pydantic import Field, JsonValue, ValidationError
import typer

from src.config import setup_script_logger
from src.config.constants import BusinessLimits
from src.config.settings import settings
from src.domain.exceptions import ConnectorAuthRequiredError
from src.domain.matching.text_normalization import comparison_key
from src.infrastructure.connectors._shared.connections import (
    load_required_access_token,
)
from src.infrastructure.connectors._shared.http_client import (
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
    RECENTLY_PLAYED_LIMIT,
)
from src.infrastructure.connectors.apple.models import (
    AppleMusicBaseModel,
    AppleMusicRecentlyPlayedResponse,
    AppleMusicRelationship,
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
    return make_apple_client(AppleMusicDeveloperAuth(DeveloperTokenProvider())), (
        user_token
    )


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
            headers={"Music-User-Token": user_token},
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

PLAYLIST_FLAGS: Final = ("canEdit", "hasCatalog", "isPublic")
TRACKS_LIMIT: Final = 100
SONG_LINK: Final = re.compile(
    r"https://music\.apple\.com/[a-z]{2}/"
    r"(?:song/(?:[^/?#]+/)?(?P<song>[0-9]+)/?(?:[?#].*)?"
    r"|album/[^?#]+\?(?:.*&)?i=(?P<in_album>[0-9]+)(?:[&#].*)?)"
)


class Resource(AppleMusicBaseModel):
    """Any resource of Apple Music, with every attribute that Apple sends."""

    id: str
    type: str = ""
    attributes: dict[str, JsonValue] = Field(default_factory=dict)
    relationships: dict[str, AppleMusicRelationship] = Field(default_factory=dict)

    def flag(self, name: str) -> str:
        """A yes-or-no attribute in words."""
        value = self.attributes.get(name)
        if not isinstance(value, bool):
            return NOT_GIVEN
        return YES if value else NO

    @property
    def play_params(self) -> dict[str, JsonValue]:
        value = self.attributes.get("playParams")
        return value if isinstance(value, dict) else {}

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


@define(frozen=True, slots=True)
class Apple:
    """Apple Music with one user's sign-in.

    Each request runs to its end before the next step, so an interrupt at a
    prompt still leaves room for the request that removes the rating.
    """

    runner: asyncio.Runner
    client: httpx2.AsyncClient
    user_token: str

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
                headers={"Music-User-Token": self.user_token},
            )
        )
        return response.raise_for_status()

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
        while True:
            response = self.send("GET", path, params={**params, "offset": len(found)})
            page = Listing.model_validate_json(response.content)
            found.extend(page.data)
            if page.next is None or not page.data:
                return Listing(data=found, meta=page.meta)


def ask[T](what: str, request: Callable[[], T]) -> T | None:
    """The answer to a request. Prints the reason when there is none."""
    try:
        return request()
    except FAILURES as failure:
        print(f"  {what}: {describe_failure(failure)}")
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


def _id_source(track: Resource, song_id: str) -> str | None:
    """Where a playlist entry names this catalogue id, if it does."""
    if track.play_params.get("catalogId") == song_id:
        return "catalogue id in playParams"
    linked = track.relationships.get("catalog")
    if linked and any(resource.id == song_id for resource in linked.data):
        return "catalogue id in the catalog relationship"
    return None


def describe_entry(song_id: str, song: Resource | None, tracks: list[Resource]) -> str:
    """Where a playlist holds a song, and what the entry tells about it.

    Without the id, an entry with the same title and artist counts: Apple can hold
    a song under another catalogue id than the one in the link.
    """
    entries = [
        (place, track, source)
        for place, track in enumerate(tracks, 1)
        if (source := _id_source(track, song_id))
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
        if self.playlist_id is None:
            return None
        path = f"/v1/me/library/playlists/{self.playlist_id}/tracks"
        tracks = ask(
            "playlist tracks",
            lambda: self.apple.read(
                path, {"limit": TRACKS_LIMIT, "include": "catalog"}, extend="dateAdded"
            ),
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
        lambda: apple.read("/v1/me/library/playlists", {}, extend="trackTypes"),
    )
    if listing is None:
        return None
    wanted = name.strip().casefold()
    named = [
        playlist
        for playlist in listing.data
        if str(playlist.attributes.get("name", "")).strip().casefold() == wanted
    ]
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
    storefront = ask("storefront", lambda: apple.read("/v1/me/storefront", {}).data)
    if not storefront:
        print("Apple didn't name the country of the account, so nothing was asked.")
        return False
    hearts_probe = HeartProbe(
        apple, storefront[0].id, find_playlist(apple, playlist), song_ids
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
    with asyncio.Runner() as runner:
        opened = runner.run(_open(user))
        if opened is None:
            raise typer.Exit(1)
        client, user_token = opened
        # The shared hooks log the URL of a refused request, which holds a song's id.
        client.event_hooks = {}
        try:
            done = probe_hearts(
                Apple(runner, client, user_token), playlist, song_ids, favorite=favorite
            )
        finally:
            runner.run(client.aclose())
    if not done:
        raise typer.Exit(1)


if __name__ == "__main__":
    setup_script_logger("probe_apple")
    # Debug lines would bury the answer.
    logging.getLogger().setLevel(logging.WARNING)
    app()
