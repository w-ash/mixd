"""Use case for the artist detail view.

Assembles what ``/artists/{id}`` renders in one transaction: the canonical
artist, its live connector mappings (each with the service's own page URL), the
library track count, the play count, the favorite flag, and the related projects
the connector payloads state.

The artist is the lead of the group that the id is in, and everything counts the
group as one. ``includes`` are the others in the group, each with its own songs.
``others`` are the artists of the library that have the lead's name and are shown
by themselves, and those that the user called different, whatever their name: else
nothing could bring one of them back.

Related projects are read out of ``raw_metadata`` rather than a relations table
— this cycle has none.
Two shapes are understood, both optional and tolerated when absent or
malformed: MusicBrainz ``aliases`` (alternative names), and Discogs ``aliases`` /
``members`` (side projects and band membership). Anything else in the payload is
ignored.
"""

from collections.abc import Iterable, Sequence
from uuid import UUID

from attrs import define, field

from src.application.use_cases._shared.artist_groups import read_namesakes
from src.application.use_cases._shared.connector_catalog import (
    ConnectorCatalog,
    default_connector_catalog,
)
from src.domain.entities.artist import ConnectorArtist
from src.domain.entities.shared import JsonDict, JsonValue
from src.domain.exceptions import NotFoundError
from src.domain.matching.artist_groups import (
    DecidedBy,
    called_different,
    joined_by,
    set_apart_by,
)
from src.domain.repositories.artist import ArtistProfile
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

    ``relation`` is ``alias`` (another name for the same act) or ``member`` (a
    person in the group, or a group the person is in).
    """

    name: str
    relation: str
    connector_name: str
    identifier: str | None = None


@define(frozen=True, slots=True)
class ComparedArtist:
    """An artist beside the one of the page, and who says that it is the same act.

    For one of the group, ``decided_by`` is who joined it. For another artist, it
    is who says that it is a different act; None while nobody does.
    """

    profile: ArtistProfile
    decided_by: DecidedBy | None


@define(frozen=True, slots=True)
class GetArtistDetailCommand:
    """Identify the artist to assemble."""

    user_id: str
    artist_id: UUID


@define(frozen=True, slots=True)
class GetArtistDetailResult:
    """Everything the artist detail page renders.

    ``shares_name`` says that one of ``others`` has the artist's name.
    """

    profile: ArtistProfile
    is_favorited: bool
    connector_mappings: list[ArtistConnectorMappingInfo] = field(factory=list)
    related: list[RelatedProject] = field(factory=list)
    includes: list[ComparedArtist] = field(factory=list)
    others: list[ComparedArtist] = field(factory=list)
    shares_name: bool = False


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
    return related


def _dedupe_key(relation: RelatedProject) -> tuple[str, str, str]:
    """Identify a relation for dedup purposes.

    An entry that carries an ``id`` is keyed on ``(connector_name, identifier,
    relation)``: it tells two entries of one service with one name apart. An
    entry with no identifier falls back to ``(name, relation)``.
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
    mapping: MappedRecord[ConnectorArtist],
    catalog: ConnectorCatalog,
    *,
    is_primary: bool,
) -> ArtistConnectorMappingInfo:
    record = mapping.record
    return ArtistConnectorMappingInfo(
        connector_name=record.connector_name,
        connector_artist_identifier=record.connector_artist_identifier,
        name=record.name,
        is_primary=is_primary,
        match_method=mapping.match_method,
        confidence=mapping.confidence,
        external_url=catalog.artist_url(
            record.connector_name, record.connector_artist_identifier
        ),
    )


def _group_mappings(
    mapped: Iterable[Sequence[MappedRecord[ConnectorArtist]]],
    catalog: ConnectorCatalog,
) -> list[ArtistConnectorMappingInfo]:
    """The mappings of a group, with one primary for each service.

    Each artist has a primary of its own, and the first artist's is shown.
    """
    infos: list[ArtistConnectorMappingInfo] = []
    has_primary: set[str] = set()
    for mapping in (mapping for mappings in mapped for mapping in mappings):
        service = mapping.record.connector_name
        is_primary = mapping.is_primary and service not in has_primary
        if is_primary:
            has_primary.add(service)
        infos.append(_to_mapping_info(mapping, catalog, is_primary=is_primary))
    return infos


def _most_songs_first(artists: Iterable[ComparedArtist]) -> list[ComparedArtist]:
    return sorted(artists, key=lambda a: (-a.profile.track_count, a.profile.artist.id))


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

            user_id = command.user_id
            groups = uow.get_artist_group_repository()
            group_of = await groups.get_groups([artist.id], user_id=user_id)
            group = group_of[artist.id]
            answers = await groups.get_answers(list(group.ids), user_id=user_id)
            parted = await groups.get_groups(
                called_different(group, answers), user_id=user_id
            )
            parted_leads = {other.lead_id for other in parted.values()}
            namesakes = await read_namesakes(
                uow, [artist.id], user_id=user_id, also=group.ids | parted_leads
            )
            same_name = namesakes.others.get(artist.id, frozenset[UUID]())
            other_groups = await groups.get_groups(
                same_name | parted_leads, user_id=user_id
            )
            profiles = namesakes.profiles
            includes = _most_songs_first(
                ComparedArtist(profiles[i], joined_by(i, group, answers))
                for i in group.ids - {artist.id}
            )

            mapped = await uow.get_artist_connector_repository().get_full_mappings(
                list(group.ids), user_id=user_id
            )
            shown_order = [
                artist.id,
                *(member.profile.artist.id for member in includes),
            ]
            mappings = [mapped.get(artist_id, []) for artist_id in shown_order]

            return GetArtistDetailResult(
                profile=profiles[artist.id],
                is_favorited=artist.id in namesakes.favorited,
                connector_mappings=_group_mappings(mappings, self.catalog),
                related=_dedupe([
                    relation
                    for its_mappings in mappings
                    for mapping in its_mappings
                    for relation in _related_from_record(mapping.record)
                ]),
                includes=includes,
                others=_most_songs_first(
                    ComparedArtist(profiles[i], set_apart_by(group, other, answers))
                    for i, other in other_groups.items()
                ),
                shares_name=bool(same_name),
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
