"""Pydantic models for MusicBrainz JSON API response shapes.

These models validate raw JSON from the MusicBrainz Web Services API and exist
ONLY in the infrastructure layer — domain models remain attrs.

Key design decisions:
- extra='ignore': forward-compatible when MusicBrainz adds new fields
- populate_by_name=True: MusicBrainz uses hyphenated keys (artist-credit)
  that need aliases, but we also want access via Pythonic names
- Required fields (id on recording/artist) have no default — ValidationError if absent
- Optional/nullable fields default sensibly (empty string, empty list, None)

Endpoint coverage:
- GET /recording?query=...  → MusicBrainzRecording (via recordings[] array)
- GET /isrc/{isrc}          → MusicBrainzRecording (via recordings[] array)
- GET /release-group?query= → MusicBrainzReleaseGroup (via release-groups[] array)
- GET /release-group/{mbid} → MusicBrainzReleaseGroup
- GET /release/{mbid}       → MusicBrainzRelease
- GET /artist?query=...     → MusicBrainzArtist (via artists[] array)
- GET /artist/{mbid}        → MusicBrainzArtist
"""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field


class MusicBrainzBaseModel(BaseModel):
    """Base model for all MusicBrainz API response shapes."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="ignore", populate_by_name=True
    )


class MusicBrainzAlias(MusicBrainzBaseModel):
    """One entry of an artist's ``aliases`` array."""

    name: str = Field(default="")
    sort_name: str | None = Field(default=None, alias="sort-name")
    type: str | None = Field(default=None)
    locale: str | None = Field(default=None)
    primary: bool | None = Field(default=None, alias="primary")


class MusicBrainzUrl(MusicBrainzBaseModel):
    """URL target of a ``url-rels`` relation."""

    resource: str


class MusicBrainzRelation(MusicBrainzBaseModel):
    """One entry of a ``relations`` array (``inc=url-rels``)."""

    type: str | None = Field(default=None)
    url: MusicBrainzUrl | None = Field(default=None)


class MusicBrainzArtist(MusicBrainzBaseModel):
    """Artist object nested inside artist-credit entries and artist lookups."""

    id: str
    name: str = Field(default="")
    type: str | None = Field(default=None)
    disambiguation: str | None = Field(default=None)
    aliases: list[MusicBrainzAlias] = Field(default_factory=list)
    relations: list[MusicBrainzRelation] = Field(default_factory=list)
    # Lucene relevance, 0-100. Present on search hits only; a direct lookup
    # and a nested artist-credit artist both leave it None.
    score: int | None = Field(default=None)


class MusicBrainzArtistCredit(MusicBrainzBaseModel):
    """Single entry in the artist-credit array."""

    name: str = Field(default="")
    joinphrase: str = Field(default="")
    artist: MusicBrainzArtist | None = Field(default=None)


class MusicBrainzReleaseGroup(MusicBrainzBaseModel):
    """The work that a set of releases are editions of.

    A search states no ``relations``, and leaves out a type or date it lacks.
    """

    id: str
    title: str = Field(default="")
    primary_type: str | None = Field(default=None, alias="primary-type")
    secondary_types: list[str] = Field(default_factory=list, alias="secondary-types")
    # "1997-05-21", "1997-05", "1997", or empty.
    first_release_date: str | None = Field(default=None, alias="first-release-date")
    artist_credit: list[MusicBrainzArtistCredit] = Field(
        default_factory=list, alias="artist-credit"
    )
    releases: list[MusicBrainzRelease] = Field(default_factory=list)
    # None when the answer was not asked for relations.
    relations: list[MusicBrainzRelation] | None = Field(default=None)


class MusicBrainzRelease(MusicBrainzBaseModel):
    """Release (album edition) object nested in a recording or a release group."""

    id: str = Field(default="")
    title: str = Field(default="")
    # Empty when the release has none.
    barcode: str | None = Field(default=None)
    artist_credit: list[MusicBrainzArtistCredit] = Field(
        default_factory=list, alias="artist-credit"
    )
    # Only a release lookup states it.
    release_group: MusicBrainzReleaseGroup | None = Field(
        default=None, alias="release-group"
    )


class MusicBrainzRecording(MusicBrainzBaseModel):
    """Recording object from search and ISRC lookup endpoints."""

    id: str
    title: str = Field(default="")
    length: int | None = Field(default=None)
    artist_credit: list[MusicBrainzArtistCredit] = Field(
        default_factory=list, alias="artist-credit"
    )
    releases: list[MusicBrainzRelease] = Field(default_factory=list)
    isrcs: list[str] = Field(default_factory=list)
