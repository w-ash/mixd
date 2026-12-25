#!/usr/bin/env python3
"""Show which kinds of play Apple Music lists as recently played.

Play three songs to the end by hand first, in this order: one from search, one
from the library, one from an own playlist. The script then reads
``/v1/me/recent/played/tracks`` twice, as mixd asks today (``types=songs``) and
with ``library-songs`` added. For each kind of play it prints whether Apple lists
it, and as which resource type.

It reads the stored token and changes nothing. It never prints a title or an id.

Usage:
    uv run python scripts/probe_apple.py [--user <id>]
"""

import asyncio
from collections.abc import Mapping, Sequence
from itertools import pairwise
import logging
from typing import Final, Literal, override

from attrs import define
import httpx2
from pydantic import ValidationError
import typer

from src.config import setup_script_logger
from src.config.constants import BusinessLimits
from src.config.settings import settings
from src.domain.exceptions import AppleMusicAuthRequiredError
from src.domain.matching.text_normalization import comparison_key
from src.infrastructure.connectors._shared.http_client import (
    make_apple_music_client,
    parse_json_response,
)
from src.infrastructure.connectors._shared.json_api import first_json_api_error
from src.infrastructure.connectors._shared.token_storage import (
    get_token_storage,
    load_required_access_token,
)
from src.infrastructure.connectors.apple_music.auth import (
    AppleMusicDeveloperAuth,
    DeveloperTokenProvider,
)
from src.infrastructure.connectors.apple_music.client import (
    APPLE_MUSIC_SERVICE,
    RECENTLY_PLAYED_LIMIT,
)
from src.infrastructure.connectors.apple_music.models import (
    AppleMusicRecentlyPlayedResponse,
    AppleMusicSong,
)

SONGS: Final = "songs"
BOTH: Final = "songs,library-songs"
MAX_PAGES: Final = 3
SHORTEST_TITLE: Final = 3

app = typer.Typer()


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
    except httpx2.HTTPStatusError as refusal:
        error = first_json_api_error(refusal.response)
        code = (error and error.code) or "none"
        status = refusal.response.status_code
        print(f"types={types}: Apple refused, HTTP {status}, code {code}")
        return None
    except httpx2.RequestError as failure:
        print(f"types={types}: no answer from Apple ({type(failure).__name__})")
        return None
    except ValidationError as mismatch:
        fields = {
            ".".join(part for part in error["loc"] if isinstance(part, str))
            for error in mismatch.errors()
        }
        print(
            f"types={types}: mixd can't read the answer, at {', '.join(sorted(fields))}"
        )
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
    try:
        user_token = await load_required_access_token(
            get_token_storage(),
            APPLE_MUSIC_SERVICE,
            user,
            missing_error=AppleMusicAuthRequiredError,
        )
    except AppleMusicAuthRequiredError as missing:
        print(missing)
        return False
    auth = AppleMusicDeveloperAuth(DeveloperTokenProvider())
    async with make_apple_music_client(auth) as client:
        return await probe(client, user_token, starts)


@app.command()
def main(
    search: str = typer.Option(prompt="Title of the song you played from search"),
    library: str = typer.Option(prompt="Title of the song you played from the library"),
    playlist: str = typer.Option(prompt="Title of the song you played from a playlist"),
    user: str = typer.Option(
        default=settings.cli.user_id or BusinessLimits.DEFAULT_USER_ID,
        show_default=False,
        help="The mixd user_id whose Apple Music connection to read.",
    ),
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


if __name__ == "__main__":
    setup_script_logger("probe_apple")
    # Debug lines would bury the answer.
    logging.getLogger().setLevel(logging.WARNING)
    app()
