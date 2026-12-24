"""Pydantic schemas for album endpoints."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.application.use_cases.get_album_detail import GetAlbumDetailResult
from src.application.use_cases.list_albums import ListAlbumsResult
from src.domain.entities.album import Album, AlbumType
from src.interface.api.schemas.common import PaginatedResponse
from src.interface.api.schemas.playlists import ArtistCreditSchema, to_artist_schema
from src.interface.api.schemas.tracks import LibraryTrackSchema, to_library_track


class AlbumSummarySchema(BaseModel):
    """One canonical album in list views.

    ``cover_url``, ``album_type``, ``release_date`` and ``release_group_mbid``
    are null until a service states them. A various-artists album can have an
    empty ``artists``; ``is_various`` says why. ``secondary_types`` are the
    MusicBrainz ones: compilation, live, remix, dj-mix, soundtrack.
    """

    id: UUID
    title: str
    artists: list[ArtistCreditSchema]
    is_various: bool
    album_type: AlbumType | None
    secondary_types: list[str]
    release_date: datetime | None
    release_group_mbid: str | None
    cover_url: str | None
    track_count: int
    play_count: int
    connectors: list[str]


class PaginatedAlbumsResponse(PaginatedResponse[AlbumSummarySchema]):
    """Standard paginated envelope for ``GET /albums``.

    ``details_pending`` says that covers, types or dates of these albums are
    being looked up, so a later read can have more.
    """

    details_pending: bool


class AlbumTrackSchema(BaseModel):
    """One track at its position on the album.

    Both numbers are null for a track whose services state no position.
    """

    disc_number: int | None
    track_number: int | None
    track: LibraryTrackSchema


class AlbumConnectorMappingSchema(BaseModel):
    """One service edition mapped to an album. ``title`` is the edition's own."""

    model_config = ConfigDict(from_attributes=True)

    connector_name: str
    connector_album_identifier: str
    title: str
    is_primary: bool
    match_method: str
    confidence: int
    external_url: str | None


class AlbumDetailSchema(AlbumSummarySchema):
    """Full album detail: the summary plus its ordered tracks and editions.

    The tracks are the library's, and ``track_count`` is how many. An album with
    none of them lists its tracks outside the library, each marked, and counts zero.
    ``details_pending`` is as on the list.
    """

    details_pending: bool

    tracks: list[AlbumTrackSchema]
    connector_mappings: list[AlbumConnectorMappingSchema]


def _summary(
    album: Album,
    *,
    track_count: int,
    play_count: int,
    connectors: list[str],
    cover_url: str | None,
) -> AlbumSummarySchema:
    return AlbumSummarySchema(
        id=album.id,
        title=album.title,
        artists=[to_artist_schema(credit) for credit in album.artists],
        is_various=album.is_various,
        album_type=album.album_type,
        secondary_types=sorted(album.secondary_types),
        release_date=album.release_date,
        release_group_mbid=album.release_group_mbid,
        cover_url=cover_url,
        track_count=track_count,
        play_count=play_count,
        connectors=connectors,
    )


def to_album_summary(album: Album, result: ListAlbumsResult) -> AlbumSummarySchema:
    """Project one listed album plus its batched side-map values."""
    return _summary(
        album,
        track_count=result.track_counts.get(album.id, 0),
        play_count=result.play_counts.get(album.id, 0),
        connectors=result.connector_names.get(album.id, []),
        cover_url=result.cover_urls.get(album.id),
    )


def to_album_detail(
    result: GetAlbumDetailResult, *, details_pending: bool
) -> AlbumDetailSchema:
    """Convert the detail use case result to the API schema."""
    summary = _summary(
        result.album,
        track_count=result.track_count,
        play_count=result.play_count,
        # Sorted, as the list page's column is.
        connectors=sorted({m.connector_name for m in result.connector_mappings}),
        cover_url=result.cover_url,
    )
    return AlbumDetailSchema.model_validate({
        **summary.model_dump(),
        "details_pending": details_pending,
        "tracks": [
            AlbumTrackSchema(
                disc_number=entry.disc_number,
                track_number=entry.track_number,
                track=to_library_track(
                    entry.track,
                    liked_track_ids=result.liked_track_ids,
                    outside_library_ids=result.outside_library_ids,
                    preference_map=result.annotations.preferences,
                    tag_map=result.annotations.tags,
                ),
            )
            for entry in result.tracks
        ],
        "connector_mappings": [
            AlbumConnectorMappingSchema.model_validate(m)
            for m in result.connector_mappings
        ],
    })
