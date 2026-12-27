"""Pydantic models for Apple Music API (JSON:API) response shapes.

These models validate raw JSON from the Apple Music API and exist ONLY in the
infrastructure layer — domain models remain attrs.

Key design decisions:
- extra='ignore': forward-compatible when Apple adds fields; only consumed
  fields are declared.
- Apple's attribute names are camelCase; fields are snake_case with a
  to_camel alias generator (populate_by_name keeps test construction easy).
- Catalog and recent-played songs reliably carry isrc + durationInMillis,
  and their playParams are ``{id, kind}`` only. A library song has no isrc, and
  names its catalog song in ``playParams.catalogId``.

Endpoint coverage:
- GET /v1/me/storefront                     → AppleMusicStorefrontResponse
- GET /v1/catalog/{storefront}/songs        → AppleMusicSongsResponse
  (ids=, filter[isrc]=, filter[equivalents]= all share the envelope)
- GET /v1/me/recent/played/tracks           → AppleMusicRecentlyPlayedResponse
- GET /v1/me/library/playlists              → AppleMusicLibraryPlaylistsResponse
- GET /v1/me/library/playlists/{id}         → AppleMusicLibraryPlaylistResponse
- POST /v1/me/library/playlists             → AppleMusicCreatedPlaylistResponse
- GET /v1/me/library/playlists/{id}/tracks  → AppleMusicPlaylistTracksResponse
- GET /v1/me/ratings/songs                  → AppleMusicRatingsResponse

JSON:API error bodies parse via the shared ``_shared.json_api`` models.
"""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from src.domain.entities.shared import JsonDict


class AppleMusicBaseModel(BaseModel):
    """Base model for all Apple Music API response shapes.

    Declares the shared model_config once — all subclasses inherit it.
    """

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="ignore", alias_generator=to_camel, populate_by_name=True
    )


class AppleMusicPlayParams(AppleMusicBaseModel):
    """Playback parameters block on a song resource.

    ``catalog_id`` matters on library resources: the resource ``id`` is the
    library identifier while ``playParams.catalogId`` carries the catalog
    identity the rest of the system matches on. Catalog and recent-played
    playParams are ``{id, kind}`` with no ``catalogId``.
    """

    id: str | None = Field(default=None)
    catalog_id: str | None = Field(default=None)


class AppleMusicSongAttributes(AppleMusicBaseModel):
    """Consumed attributes of a song resource."""

    name: str
    artist_name: str = Field(default="")
    album_name: str = Field(default="")
    duration_in_millis: int = Field(default=0)
    isrc: str | None = Field(default=None)
    release_date: str | None = Field(default=None)
    play_params: AppleMusicPlayParams | None = Field(default=None)
    # Whether the user likes the song. Only where the request asked for it.
    in_favorites: bool | None = Field(default=None, exclude=True)
    # Position on the album. Excluded from ``model_dump()``, which is what
    # ``raw_metadata`` stores.
    disc_number: int | None = Field(default=None, exclude=True)
    track_number: int | None = Field(default=None, exclude=True)


class AppleMusicResourceId(AppleMusicBaseModel):
    """One linked resource of a relationship — only the id is consumed."""

    id: str


class AppleMusicRelationship(AppleMusicBaseModel):
    """The resources one relationship links."""

    data: list[AppleMusicResourceId] = Field(default_factory=list)


class AppleMusicSongRelationships(AppleMusicBaseModel):
    """Consumed relationships of a song resource."""

    albums: AppleMusicRelationship | None = Field(default=None)


class AppleMusicSong(AppleMusicBaseModel):
    """Song resource from catalog and recently-played endpoints.

    Catalog lookups carry ``relationships``; recently-played songs do not.
    """

    id: str
    type: str = Field(default="songs")
    attributes: AppleMusicSongAttributes
    # Excluded from ``model_dump()``, which is what ``raw_metadata`` stores.
    relationships: AppleMusicSongRelationships | None = Field(
        default=None, exclude=True
    )


class AppleMusicStorefrontAttributes(AppleMusicBaseModel):
    """Consumed attributes of a storefront."""

    # The values that the ``l`` parameter of a request takes, such as ``"en-US"``.
    supported_language_tags: list[str] = Field(default_factory=list)


class AppleMusicStorefront(AppleMusicBaseModel):
    """Storefront resource: the country of an account, such as ``"us"``."""

    id: str
    attributes: AppleMusicStorefrontAttributes = Field(
        default_factory=AppleMusicStorefrontAttributes
    )


class AppleMusicStorefrontResponse(AppleMusicBaseModel):
    """Envelope for GET /v1/me/storefront."""

    data: list[AppleMusicStorefront] = Field(default_factory=list)


class AppleMusicSongsResponse(AppleMusicBaseModel):
    """Paged envelope of song resources (catalog lookups)."""

    data: list[AppleMusicSong] = Field(default_factory=list)
    next: str | None = Field(default=None)


class AppleMusicRecentlyPlayedResponse(AppleMusicBaseModel):
    """Paged envelope for GET /v1/me/recent/played/tracks."""

    data: list[AppleMusicSong] = Field(default_factory=list)
    next: str | None = Field(default=None)


class AppleMusicDescription(AppleMusicBaseModel):
    """What the user wrote about a playlist."""

    standard: str | None = Field(default=None)


class AppleMusicPlaylistArtwork(AppleMusicBaseModel):
    """The cover of a playlist. Its address can leave the size open."""

    url: str | None = Field(default=None)


class AppleMusicLibraryPlaylistAttributes(AppleMusicBaseModel):
    """Consumed attributes of a playlist in the user's library."""

    name: str
    can_edit: bool
    # Whether it is also a playlist of the public catalog.
    has_catalog: bool
    is_public: bool = Field(default=False)
    description: AppleMusicDescription | None = Field(default=None)
    artwork: AppleMusicPlaylistArtwork | None = Field(default=None)


class AppleMusicLibraryPlaylist(AppleMusicBaseModel):
    """A playlist in the user's library."""

    id: str
    attributes: AppleMusicLibraryPlaylistAttributes


class AppleMusicLibraryPlaylistResponse(AppleMusicBaseModel):
    """Envelope for GET /v1/me/library/playlists/{id}."""

    data: list[AppleMusicLibraryPlaylist]


class AppleMusicCreatedPlaylistResponse(AppleMusicBaseModel):
    """Envelope for the answer to a create: the one playlist that it made."""

    data: tuple[AppleMusicResourceId]


class AppleMusicLibraryPlaylistsResponse(AppleMusicBaseModel):
    """Paged envelope for GET /v1/me/library/playlists.

    The playlists stay raw, so that one that can't be read doesn't cost the others.
    """

    data: list[JsonDict]
    next: str | None = Field(default=None)


class AppleMusicListMeta(AppleMusicBaseModel):
    """What Apple says about a whole list, next to one page of it."""

    total: int | None = Field(default=None)


class AppleMusicPlaylistTracksResponse(AppleMusicBaseModel):
    """Paged envelope for the tracks of a library playlist.

    The entries stay raw, so that one that can't be read doesn't cost the page.
    """

    data: list[JsonDict]
    next: str | None = Field(default=None)
    meta: AppleMusicListMeta = Field(default_factory=AppleMusicListMeta)


class AppleMusicRatingAttributes(AppleMusicBaseModel):
    """What the user said about a song: 1 likes it, -1 dislikes it."""

    value: int | None = Field(default=None)


class AppleMusicRating(AppleMusicBaseModel):
    """The user's rating of one song, under the song's id."""

    id: str
    attributes: AppleMusicRatingAttributes = Field(
        default_factory=AppleMusicRatingAttributes
    )


class AppleMusicRatingsResponse(AppleMusicBaseModel):
    """Envelope for GET /v1/me/ratings/songs. A song without a rating is left out."""

    data: list[AppleMusicRating]
