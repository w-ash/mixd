"""The entries of a library playlist, with the catalog's songs for them.

A library entry has no ISRC, and only names its catalog song. Hearts and playlists
read their pages through here, so that one song is the same in both.
"""

from collections.abc import Sequence

from attrs import define
from pydantic import ValidationError

from src.config import get_logger
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import ServiceUnavailableError
from src.infrastructure.connectors.apple.client import AppleMusicAPIClient
from src.infrastructure.connectors.apple.models import AppleMusicSong
from src.infrastructure.connectors.apple.storefront import resolve_storefront

logger = get_logger(__name__).bind(service="apple_library_songs")


@define(frozen=True, slots=True)
class LibraryEntry:
    """One entry of a library playlist."""

    raw: JsonDict
    # The catalog song. A song that left the catalog is what the entry says of it.
    # None: a video, a file of the user's own, or an entry that can't be read.
    song: AppleMusicSong | None = None
    readable: bool = True


async def read_entries(
    client: AppleMusicAPIClient, page: Sequence[JsonDict]
) -> list[LibraryEntry]:
    """Give each raw entry of a page its catalog song, in the order of the page.

    Raises:
        ServiceUnavailableError: If the catalog gave no answer about a song.
    """
    # The id that an entry names, and what the entry says of the song.
    named: dict[int, tuple[str, AppleMusicSong | None]] = {}
    unreadable: set[int] = set()
    for place, raw in enumerate(page):
        if raw.get("type") != "library-songs":
            continue
        try:
            song = AppleMusicSong.model_validate(raw)
        except ValidationError as error:
            logger.warning("A library song can't be read", error=str(error))
            unreadable.add(place)
            if catalog_id := _named_id(raw):
                named[place] = (catalog_id, None)
            continue
        play_params = song.attributes.play_params
        if play_params is not None and play_params.catalog_id is not None:
            named[place] = (play_params.catalog_id, song)

    known = await _catalog_songs(
        client, list(dict.fromkeys(catalog_id for catalog_id, _ in named.values()))
    )
    songs = {
        place: known.get(catalog_id, song)
        for place, (catalog_id, song) in named.items()
    }
    return [
        LibraryEntry(
            raw,
            songs.get(place),
            readable=place not in unreadable or songs.get(place) is not None,
        )
        for place, raw in enumerate(page)
    ]


def _named_id(raw: JsonDict) -> str | None:
    """The catalog id in an entry that can't be read otherwise."""
    found: JsonValue = raw
    for key in ("attributes", "playParams", "catalogId"):
        found = found.get(key) if isinstance(found, dict) else None
    return found if isinstance(found, str) else None


async def _catalog_songs(
    client: AppleMusicAPIClient, ids: Sequence[str]
) -> dict[str, AppleMusicSong]:
    if not ids:
        return {}
    storefront = await resolve_storefront(client)
    lookup = storefront and await client.get_songs_by_ids(storefront, ids)
    if not lookup or lookup.failed_values:
        raise ServiceUnavailableError(
            "Apple Music did not answer about the songs of a playlist"
        )
    return {song.id: song for song in lookup.songs}
