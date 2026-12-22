"""What MusicBrainz states about an album."""

from datetime import datetime

from attrs import define

from src.domain.entities.album import AlbumType


@define(frozen=True, slots=True)
class ReleaseGroup:
    """One MusicBrainz release group: the work that its releases are editions of.

    ``primary_credit`` is the first credited name, as the release group spells
    it.
    """

    mbid: str
    title: str
    primary_credit: str | None
    album_type: AlbumType | None
    secondary_types: frozenset[str]
    first_release_date: datetime | None
