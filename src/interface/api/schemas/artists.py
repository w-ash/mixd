"""Pydantic v2 schemas for artist API endpoints.

Naming note: the credit schema on a track is ``ArtistCreditSchema``
(``schemas/playlists.py``) — a credited *name* on one track, not an entity. The
canonical artist rows this module serves are ``ArtistSummarySchema`` and
``ArtistDetailSchema``.
"""

from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from src.application.use_cases.get_artist_detail import (
    ComparedArtist,
    GetArtistDetailResult,
)
from src.application.use_cases.list_artists import ListArtistsResult
from src.domain.entities.artist import Artist, ArtistKind
from src.domain.matching.artist_groups import (
    AnswerChanges,
    ArtistAnswer,
    DecidedBy,
    pair_of,
)
from src.domain.repositories.artist import ArtistProfile
from src.interface.api.schemas.common import PaginatedResponse


class SameNameSchema(BaseModel):
    """What tells an artist from another one in the list that has its name.

    ``disambiguation`` is how MusicBrainz describes the act. ``example_title`` is
    the artist's library song with the most plays.
    """

    disambiguation: str | None
    example_title: str | None


class ArtistSummarySchema(BaseModel):
    """One canonical artist in list views.

    Artists that are shown as one are one row, with the totals of all of them.
    ``same_name`` is set when another artist in the list has the name.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    mbid: str | None = None
    kind: ArtistKind | None = None
    track_count: int = 0
    play_count: int = 0
    is_favorited: bool = False
    connectors: list[str] = Field(default_factory=list)
    same_name: SameNameSchema | None = None


class PaginatedArtistsResponse(PaginatedResponse[ArtistSummarySchema]):
    """Standard paginated envelope for ``GET /artists``.

    ``details_pending`` says that some of these artists are being looked up, so
    a later read can have more.
    """

    details_pending: bool


class ArtistConnectorMappingSchema(BaseModel):
    """One live mapping on an artist, with the service's own page for it."""

    model_config = ConfigDict(from_attributes=True)

    connector_name: str
    connector_artist_identifier: str
    name: str
    is_primary: bool = False
    match_method: str = ""
    confidence: int = 0
    external_url: str | None = None


class RelatedProjectSchema(BaseModel):
    """A name a connector payload links to this artist.

    ``relation`` is ``alias`` or ``member`` — see
    ``GetArtistDetailUseCase`` for where each comes from.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str
    relation: str
    connector_name: str
    identifier: str | None = None


class ComparedArtistSchema(SameNameSchema):
    """An artist beside the one of the page.

    ``decided_by`` says who joined an artist that the page includes. For another
    artist with the name, it says who called it a different act: ``user``,
    ``musicbrainz``, or null while nobody did.
    """

    id: UUID
    name: str
    track_count: int
    play_count: int
    decided_by: DecidedBy | None


class ArtistDetailSchema(ArtistSummarySchema):
    """Full artist detail: the summary plus mappings and related names.

    ``includes`` are the artists that are shown as part of this one, each with its
    own songs. ``others`` are the other artists in the library with its name.
    ``details_pending`` is as on the list.
    """

    details_pending: bool
    includes: list[ComparedArtistSchema] = Field(default_factory=list)
    # Also an artist with another name that the user called different.
    others: list[ComparedArtistSchema] = Field(default_factory=list)
    connector_mappings: list[ArtistConnectorMappingSchema] = Field(default_factory=list)
    related: list[RelatedProjectSchema] = Field(default_factory=list)


class SameArtistRequest(BaseModel):
    """Body for ``PUT /artists/{artist_id}/answers/{other_id}``."""

    same: bool = Field(
        description="True: the same act, shown as one. False: two acts, shown apart"
    )


class SaidSchema(BaseModel):
    """What the user said about two artists, and when."""

    same: bool
    answered_at: AwareDatetime


class ReplacedAnswerSchema(BaseModel):
    """What two artists had before an answer; ``said`` is null for no answer."""

    artist_id: UUID
    other_id: UUID
    said: SaidSchema | None


class ReplacedAnswersSchema(BaseModel):
    """What an answer about two artists replaced, which undoes it.

    A client sends it back as it is: an answer is about whole groups, so it can
    replace answers about artists that the client did not name.
    """

    replaced: list[ReplacedAnswerSchema]

    def to_changes(self) -> AnswerChanges:
        """The answers to write."""
        pairs = ((pair_of(row.artist_id, row.other_id), row) for row in self.replaced)
        return {
            pair: None
            if row.said is None
            else ArtistAnswer(pair, row.said.same, row.said.answered_at)
            for pair, row in pairs
        }


class FavoriteArtistResponse(BaseModel):
    """Result of a favorite write — ``changed`` is False on a repeat.

    ``artist_id`` is the artist that the favorited one is shown as.
    """

    model_config = ConfigDict(from_attributes=True)

    artist_id: UUID
    is_favorited: bool
    changed: bool


class MintArtistsRequest(BaseModel):
    """Body for ``POST /artists/mint``."""

    limit: int | None = Field(
        default=None, ge=1, le=100_000, description="Cap how many tracks to walk"
    )
    dry_run: bool = Field(
        default=False, description="Report what would be minted, write nothing"
    )


def _to_same_name(profile: ArtistProfile) -> SameNameSchema:
    return SameNameSchema(
        disambiguation=profile.disambiguation, example_title=profile.example_title
    )


def _to_compared_artist(compared: ComparedArtist) -> ComparedArtistSchema:
    profile = compared.profile
    return ComparedArtistSchema(
        id=profile.artist.id,
        name=profile.artist.name,
        disambiguation=profile.disambiguation,
        track_count=profile.track_count,
        play_count=profile.play_count,
        example_title=profile.example_title,
        decided_by=compared.decided_by,
    )


def to_replaced_answers(replaced: AnswerChanges) -> ReplacedAnswersSchema:
    """Project what an answer replaced."""
    return ReplacedAnswersSchema(
        replaced=[
            ReplacedAnswerSchema(
                artist_id=artist_id,
                other_id=other_id,
                said=None
                if answer is None
                else SaidSchema(same=answer.same, answered_at=answer.answered_at),
            )
            for (artist_id, other_id), answer in replaced.items()
        ]
    )


def to_artist_summary(artist: Artist, result: ListArtistsResult) -> ArtistSummarySchema:
    """Project one listed artist plus its batched side-map values."""
    namesake = result.namesakes.get(artist.id)
    return ArtistSummarySchema(
        id=artist.id,
        name=artist.name,
        mbid=artist.mbid,
        kind=artist.kind,
        track_count=result.track_counts.get(artist.id, 0),
        play_count=result.play_counts.get(artist.id, 0),
        is_favorited=artist.id in result.favorited_ids,
        connectors=result.connector_names.get(artist.id, []),
        same_name=None if namesake is None else _to_same_name(namesake),
    )


def to_artist_detail(
    result: GetArtistDetailResult, *, details_pending: bool
) -> ArtistDetailSchema:
    """Convert the detail use case result to the API schema."""
    mappings = [
        ArtistConnectorMappingSchema.model_validate(m)
        for m in result.connector_mappings
    ]
    profile = result.profile
    return ArtistDetailSchema(
        id=profile.artist.id,
        name=profile.artist.name,
        mbid=profile.artist.mbid,
        kind=profile.artist.kind,
        track_count=profile.track_count,
        play_count=profile.play_count,
        is_favorited=result.is_favorited,
        # Distinct services, in mapping order — the badge row on the detail
        # header shows the same vocabulary the list page's column does.
        connectors=list(dict.fromkeys(m.connector_name for m in mappings)),
        same_name=_to_same_name(profile) if result.shares_name else None,
        includes=[_to_compared_artist(member) for member in result.includes],
        others=[_to_compared_artist(other) for other in result.others],
        connector_mappings=mappings,
        related=[RelatedProjectSchema.model_validate(r) for r in result.related],
        details_pending=details_pending,
    )
