"""Use case for the artist detail view.

Assembles what ``/artists/{id}`` renders in one transaction: the canonical
artist, its live connector mappings (each with the service's own page URL), the
library track count, the play count, the favorite flag, and the related projects
the connector payloads state.

Related projects are read out of ``raw_metadata`` rather than a relations table
— this cycle has none.
Three shapes are understood, all optional and all tolerated when absent or
malformed: MusicBrainz ``aliases`` (alternative names), MusicBrainz ``url_rels``
(the same project's id on another service), and Discogs ``aliases`` / ``members``
(side projects and band membership). Anything else in the payload is ignored.
"""

from collections.abc import Sequence
from uuid import UUID

from attrs import define, field

from src.application.use_cases._shared.connector_catalog import (
    ConnectorCatalog,
    default_connector_catalog,
)
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import NotFoundError
from src.domain.repositories.connector_record import MappedRecord
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class ArtistConnectorMappingInfo:
    """One live mapping on an artist, with the service's own page for it."""

    connector_name: str
    connector_artist_identifier: str
    name: str
    is_primary: bool = False
    match_method: str = ""
    confidence: int = 0
    external_url: str | None = None


@define(frozen=True, slots=True)
class RelatedProject:
    """A name a connector payload links to this artist.

    ``relation`` is one of ``alias`` (another name for the same act),
    ``same_as`` (this act's id on another service) or ``member`` (a person in
    the group, or a group the person is in).
    """

    name: str
    relation: str
    connector_name: str
    identifier: str | None = None


@define(frozen=True, slots=True)
class GetArtistDetailCommand:
    """Identify the artist to assemble."""

    user_id: str
    artist_id: UUID


@define(frozen=True, slots=True)
class GetArtistDetailResult:
    """Everything the artist detail page renders."""

    artist: Artist
    track_count: int
    play_count: int
    is_favorited: bool
    connector_mappings: list[ArtistConnectorMappingInfo] = field(factory=list)
    related: list[RelatedProject] = field(factory=list)


def _as_str(value: JsonValue) -> str | None:
    """A non-empty string, or None — connector payloads are untrusted shapes."""
    if isinstance(value, str) and value.strip():
        return value
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return None


def _entries(raw: JsonDict, key: str) -> list[JsonValue]:
    value = raw.get(key)
    return list(value) if isinstance(value, list) else []


def _named_relation(
    entry: JsonValue, relation: str, connector_name: str
) -> RelatedProject | None:
    """Build a relation from a ``{"name": …}`` object or a bare string."""
    if (name := _as_str(entry)) is not None:
        return RelatedProject(
            name=name, relation=relation, connector_name=connector_name
        )
    if not isinstance(entry, dict):
        return None
    name = _as_str(entry.get("name"))
    if name is None:
        return None
    return RelatedProject(
        name=name,
        relation=relation,
        connector_name=connector_name,
        identifier=_as_str(entry.get("id")),
    )


def _url_rel_relation(entry: JsonValue) -> RelatedProject | None:
    """Turn one MusicBrainz ``url_rels`` entry into a ``same_as`` relation."""
    if not isinstance(entry, dict):
        return None
    service = _as_str(entry.get("service"))
    identifier = _as_str(entry.get("identifier"))
    if service is None or identifier is None:
        return None
    return RelatedProject(
        name=service,
        relation="same_as",
        connector_name=service,
        identifier=identifier,
    )


def _related_from_record(record: ConnectorArtist) -> list[RelatedProject]:
    """Related projects one connector record's payload states."""
    raw = record.raw_metadata
    connector = record.connector_name
    related = [
        relation
        for entry in _entries(raw, "aliases")
        if (relation := _named_relation(entry, "alias", connector)) is not None
    ]
    related += [
        relation
        for entry in _entries(raw, "members")
        if (relation := _named_relation(entry, "member", connector)) is not None
    ]
    related += [
        relation
        for entry in _entries(raw, "url_rels")
        if (relation := _url_rel_relation(entry)) is not None
    ]
    return related


def _dedupe_key(relation: RelatedProject) -> tuple[str, str, str]:
    """Identify a relation for dedup purposes.

    An entry with an identifier (MusicBrainz ``url_rels``, and any alias or
    member entry that happens to carry an ``id``) is keyed on
    ``(connector_name, identifier, relation)`` — the identifier distinguishes
    same-service entries that share a display name, e.g. two Spotify
    ``url_rels`` for an artist's alias projects. An entry with no identifier
    (MusicBrainz ``is person`` / ``member of band``, Discogs aliases) falls
    back to the original ``(name, relation)`` key.
    """
    if relation.identifier is not None:
        return (relation.connector_name, relation.identifier, relation.relation)
    return (relation.name.casefold(), "", relation.relation)


def _dedupe(related: Sequence[RelatedProject]) -> list[RelatedProject]:
    """First occurrence wins — two services can state the same alias."""
    seen: set[tuple[str, str, str]] = set()
    unique: list[RelatedProject] = []
    for relation in related:
        key = _dedupe_key(relation)
        if key not in seen:
            seen.add(key)
            unique.append(relation)
    return unique


def _to_mapping_info(
    mapping: MappedRecord[ConnectorArtist], catalog: ConnectorCatalog
) -> ArtistConnectorMappingInfo:
    record = mapping.record
    return ArtistConnectorMappingInfo(
        connector_name=record.connector_name,
        connector_artist_identifier=record.connector_artist_identifier,
        name=record.name,
        is_primary=mapping.is_primary,
        match_method=mapping.match_method,
        confidence=mapping.confidence,
        external_url=catalog.artist_url(
            record.connector_name, record.connector_artist_identifier
        ),
    )


@define(slots=True)
class GetArtistDetailUseCase:
    """Assemble one artist's detail view.

    ``catalog`` answers each mapping's "open on <service>" link from the
    connector registry's ``artist_url`` hooks.
    """

    catalog: ConnectorCatalog = field(factory=default_connector_catalog)

    async def execute(
        self, command: GetArtistDetailCommand, uow: UnitOfWorkProtocol
    ) -> GetArtistDetailResult:
        """Read the artist and everything the detail page hangs off it.

        Raises:
            NotFoundError: The artist does not exist, or belongs to another user.
        """
        async with uow:
            artist_repo = uow.get_artist_repository()
            artist = await artist_repo.get_artist_by_id(
                command.artist_id, user_id=command.user_id
            )
            if artist is None:
                raise NotFoundError(f"Artist {command.artist_id} not found")

            mappings = (
                await uow.get_artist_connector_repository().get_full_mappings_for_owner(
                    command.artist_id, user_id=command.user_id
                )
            )
            counts = await artist_repo.count_tracks_by_artist(
                [command.artist_id], user_id=command.user_id
            )
            plays = await artist_repo.count_plays_by_artist(
                [command.artist_id], user_id=command.user_id
            )
            favorited = (
                await uow.get_artist_favorite_repository().get_favorite_status_batch(
                    [command.artist_id], user_id=command.user_id
                )
            )

            related: list[RelatedProject] = []
            for mapping in mappings:
                related.extend(_related_from_record(mapping.record))

            return GetArtistDetailResult(
                artist=artist,
                track_count=counts.get(command.artist_id, 0),
                play_count=plays.get(command.artist_id, 0),
                is_favorited=command.artist_id in favorited,
                connector_mappings=[
                    _to_mapping_info(m, self.catalog) for m in mappings
                ],
                related=_dedupe(related),
            )


async def run_get_artist_detail(
    *, user_id: str, artist_id: UUID
) -> GetArtistDetailResult:
    """Read one artist's detail view via ``execute_use_case`` — the CLI's entry."""
    from src.application.runner import execute_use_case

    command = GetArtistDetailCommand(user_id=user_id, artist_id=artist_id)
    return await execute_use_case(
        lambda uow: GetArtistDetailUseCase().execute(command, uow),
        user_id=user_id,
    )
