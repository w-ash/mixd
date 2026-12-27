"""Fill in what a batch of albums lacks: cover, track order, type and date.

An import mints an album from a track payload, which names it and its artist.
The rest is fetched when somebody opens a page that shows the album
(``detail_fetch``), or for the whole library from the CLI. One album is a batch
of one.

**The services first.** Each edition that was never read gives its cover, its
barcode, its credits and its tracks' positions. Every service that can read an
album is asked for its own, and one that fails costs only those. An edition that an
earlier release stored without its cover takes it from the stored payload, or is read
again. That is committed before MusicBrainz is asked, which can take much longer to
answer. An album credited by a guess, from the user's own tracks on it, takes the
credit that its primary edition states: the search by name needs the right artist.

**Then MusicBrainz**, for the albums on no release group: by barcode, and by
title and artist for those that no barcode found. What one step found is
committed before the next one asks, and no connection is held meanwhile.

**Resume.** ``albums.enriched_at`` says that the services answered, whatever
they found. An album that one of them did not answer for is not marked, so it
is asked about again. :func:`~src.domain.matching.batch_answers.is_due` is the
rule.

**Join.** Two of the user's albums become the one that the user has had for longest
when they are one product or one work, and nothing speaks against it. Those with one
barcode join before MusicBrainz is asked: see ``joined_by_barcode``. Those on one
release group join after it: see ``joined_by_release_group``. Those that stay apart
keep the identity, and only the first maps it. An album that takes over an unread
edition is due again.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence, Set as AbstractSet
from functools import partial
from uuid import UUID

from attrs import define, evolve, field

from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases._shared.connector_catalog import descriptors_with
from src.application.use_cases._shared.connector_resolver import (
    resolve_album_payload_connector,
)
from src.application.use_cases._shared.due_batches import enrich_in_batches
from src.config import create_evaluation_service, get_logger
from src.domain.entities.album import Album, ConnectorAlbum
from src.domain.entities.operations import OperationResult
from src.domain.entities.playlist import MUSICBRAINZ_CONNECTOR
from src.domain.entities.progress import ProgressEmitter
from src.domain.entities.track import ConnectorArtistCredit
from src.domain.matching.album_enrichment import (
    AlbumEnrichmentProviderProtocol,
    AlbumPayload,
    AlbumQuery,
    ReleaseGroup,
)
from src.domain.matching.album_resolution import (
    AlbumDescription,
    ShelvedAlbum,
    agreeing_release_groups,
    describe_album,
    is_edition_of,
    joined_by_barcode,
    joined_by_release_group,
    release_group_by_barcode,
    titles_agree,
    with_stated_credit,
    work_title,
)
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.matching.levelled_confidence import calculate_album_confidence
from src.domain.matching.types import AlbumEvidence
from src.domain.repositories.album import AlbumEdition, AlbumIdentity
from src.domain.repositories.resolution import ResolutionDecision
from src.domain.repositories.uow import UnitOfWorkProtocol

logger = get_logger(__name__)


@define(frozen=True, slots=True)
class EnrichAlbumsCommand:
    """The albums to fill in."""

    user_id: str
    album_ids: tuple[UUID, ...] = field(converter=tuple)


@define(frozen=True, slots=True)
class EnrichAlbumsResult:
    """What the services gave for one batch.

    ``unanswered`` are the albums that one of them did not answer for. ``is_outage``
    says that MusicBrainz was asked and answered nothing.
    """

    identified: int
    unanswered: frozenset[UUID]
    is_outage: bool


@define(frozen=True, slots=True)
class _Question:
    """An album on no release group, as MusicBrainz is asked about it."""

    description: AlbumDescription
    barcodes: frozenset[str]

    @property
    def query(self) -> AlbumQuery | None:
        """The search by name. An album with no single artist has none."""
        artist = self.description.primary_artist
        return (
            AlbumQuery(work_title(self.description.title), artist) if artist else None
        )


@define(frozen=True, slots=True)
class _Joined:
    """What each album (key of ``into``) became part of.

    ``due`` are the albums that took over an edition that nobody read.
    """

    into: Mapping[UUID, UUID] = field(factory=dict[UUID, UUID])
    due: frozenset[UUID] = frozenset()


# What MusicBrainz says each album is, and why they match.
type _Identities = BatchAnswers[UUID, tuple[ReleaseGroup, AlbumEvidence]]


@define(slots=True)
class EnrichAlbumsUseCase:
    """Complete albums from their services and identify them on MusicBrainz."""

    async def execute(
        self, command: EnrichAlbumsCommand, uow: UnitOfWorkProtocol
    ) -> EnrichAlbumsResult:
        """Fill in one batch of albums."""
        user_id = command.user_id
        async with uow:
            albums, editions = await _load(uow, command)
            if await _fill_from_payloads(uow, editions):
                albums, editions = await _load(uow, command)
            unread: set[UUID] = set()
            if to_read := _unread_editions(albums, editions):
                unread = await _read_editions(uow, to_read)
                albums, editions = await _load(uow, command)
            albums = await _with_stated_credits(uow, albums, editions, user_id=user_id)
            await commit_batch(uow)

            joined = await _join_by_barcode(
                uow, editions, unread=unread, user_id=user_id
            )
            if joined.into:
                unread |= joined.due
                albums, editions = await _load(uow, command)
            await _map_by_barcode(uow, editions, user_id=user_id)
            await commit_batch(uow)

            provider = uow.get_album_enrichment_provider()
            questions = {
                album.id: _question(album, editions.get(album.id, ()))
                for album in albums
                if album.release_group_mbid is None
            }
            by_barcode = await _identify_by_barcode(questions, provider)
            unread |= await _write(
                uow,
                list(by_barcode.found),
                by_barcode.found,
                unanswered=unread,
                user_id=user_id,
            )
            await commit_batch(uow)

            # An album whose barcode got no answer waits for that better evidence.
            waiting = by_barcode.unanswered | by_barcode.unusable
            settled = by_barcode.found.keys() | waiting
            by_name = await _identify_by_name(
                {i: q for i, q in questions.items() if i not in settled}, provider
            )
            unanswered = unread | waiting | by_name.unanswered
            unanswered |= await _write(
                uow,
                [album.id for album in albums if album.id not in by_barcode.found],
                by_name.found,
                unanswered=unanswered,
                user_id=user_id,
            )
            await uow.commit()
        return EnrichAlbumsResult(
            identified=len(by_barcode.found) + len(by_name.found),
            unanswered=frozenset(command.album_ids) & unanswered,
            is_outage=_is_outage(questions, by_barcode.unanswered | by_name.unanswered),
        )


def _is_outage(
    questions: Mapping[UUID, _Question], unanswered: AbstractSet[UUID]
) -> bool:
    """Whether MusicBrainz was asked about albums and answered for none of them."""
    asked = {
        i for i, question in questions.items() if question.barcodes or question.query
    }
    return bool(asked) and asked <= unanswered


async def _load(
    uow: UnitOfWorkProtocol, command: EnrichAlbumsCommand
) -> tuple[list[Album], dict[UUID, list[AlbumEdition]]]:
    """The albums of the batch that are still there, and their editions."""
    repository = uow.get_album_repository()
    return (
        await repository.get_owned(command.album_ids, user_id=command.user_id),
        await repository.find_editions(command.album_ids, user_id=command.user_id),
    )


# ---------------------------------------------------------------------------
# The services
# ---------------------------------------------------------------------------


async def _fill_from_payloads(
    uow: UnitOfWorkProtocol, editions: Mapping[UUID, Sequence[AlbumEdition]]
) -> bool:
    """Give the editions without a cover what their stored payloads state.

    An earlier release stores a payload and leaves the album's own fields empty.
    """
    bare = {
        edition.record.id
        for held in editions.values()
        for edition in _service_editions(held)
        if not edition.record.covers
    }
    filled = await uow.get_album_placement_repository().fill_stored_facts(sorted(bare))
    return filled > 0


def _unread_editions(
    albums: Sequence[Album], editions: Mapping[UUID, Sequence[AlbumEdition]]
) -> dict[str, dict[str, set[UUID]]]:
    """The editions to read: by service and identifier, the albums that are on each.

    Only a full album object states a barcode, so an edition with one was read. When
    its cover is not stored, it is read again. One that only an album's tracks are on
    is read when it has the album's title.
    """
    readers = {service.name for service in descriptors_with("album_lookup")}
    unread: dict[str, dict[str, set[UUID]]] = {}
    for album in albums:
        for edition in editions.get(album.id, ()):
            record = edition.record
            if (
                record.connector_name in readers
                and (record.barcode is None or not record.covers)
                and (edition.is_mapped or titles_agree(album.title, record.title))
            ):
                of_service = unread.setdefault(record.connector_name, {})
                of_service.setdefault(record.connector_album_identifier, set()).add(
                    album.id
                )
    return unread


async def _read_editions(
    uow: UnitOfWorkProtocol, unread: Mapping[str, Mapping[str, AbstractSet[UUID]]]
) -> set[UUID]:
    """Store what each service says of its editions; return the albums left without."""
    without: set[UUID] = set()
    for service, asked in unread.items():
        await commit_batch(uow)
        payloads = await _ask(uow, service, list(asked))
        if payloads.found:
            _ = await uow.get_connector_repository().store_album_payloads(
                service, list(payloads.found.values())
            )
        without.update(*(asked[identifier] for identifier in payloads.unanswered))
    return without


async def _ask(
    uow: UnitOfWorkProtocol, service: str, identifiers: Sequence[str]
) -> BatchAnswers[str, AlbumPayload]:
    """The service's own album objects. A fault costs only what they would add."""
    try:
        source = resolve_album_payload_connector(service, uow)
        return await source.get_album_payloads(identifiers)
    except Exception:
        logger.warning(
            "Albums not read",
            connector=service,
            albums=len(identifiers),
            exc_info=True,
        )
        return BatchAnswers(unanswered=frozenset(identifiers))


async def _with_stated_credits(
    uow: UnitOfWorkProtocol,
    albums: Sequence[Album],
    editions: Mapping[UUID, Sequence[AlbumEdition]],
    *,
    user_id: str,
) -> list[Album]:
    """The albums with the credit that their primary editions state, saved."""
    credited = [
        with_stated_credit(album, _stated_credits(editions.get(album.id, ())))
        for album in albums
    ]
    corrected = [
        after for before, after in zip(albums, credited, strict=True) if after != before
    ]
    if corrected:
        repository = uow.get_album_repository()
        _ = await repository.lock([album.id for album in corrected], user_id=user_id)
        await repository.set_credits(corrected, user_id=user_id)
    return credited


def _stated_credits(
    editions: Sequence[AlbumEdition],
) -> list[Sequence[ConnectorArtistCredit]]:
    """What the primary editions say, the one with the most of its tracks first."""
    return [
        edition.record.artists
        for edition in _service_editions(editions)
        if edition.is_primary
    ]


def _service_editions(editions: Sequence[AlbumEdition]) -> list[AlbumEdition]:
    """The editions of the streaming services."""
    return [e for e in editions if e.record.connector_name != MUSICBRAINZ_CONNECTOR]


# ---------------------------------------------------------------------------
# One barcode
# ---------------------------------------------------------------------------


async def _join_by_barcode(
    uow: UnitOfWorkProtocol,
    editions: Mapping[UUID, Sequence[AlbumEdition]],
    *,
    unread: AbstractSet[UUID],
    user_id: str,
) -> _Joined:
    """Join the batch's albums with those that have one of their barcodes.

    What the services said is committed, so of two lookups that each read one half,
    the later one sees both. An album with an edition in ``unread`` stays: it is due,
    and joins when it was read. The album that stays keeps its MusicBrainz identity,
    or takes the one of an album that goes.
    """
    barcodes = {
        edition.record.barcode
        for held in editions.values()
        for edition in held
        if edition.is_mapped and edition.record.barcode
    }
    meeting = await _meeting(uow, barcodes, user_id=user_id)
    if not joined_by_barcode(meeting.values()):
        return _Joined()
    await uow.get_track_repository().acquire_ingest_lock(user_id)
    repository = uow.get_album_repository()
    locked = await repository.lock(list(meeting), user_id=user_id)
    # Another batch can have changed them since.
    meeting = await _meeting(uow, barcodes, user_id=user_id)
    joined = {
        album_id: kept_id
        for album_id, kept_id in joined_by_barcode(meeting.values()).items()
        if album_id not in unread and {album_id, kept_id} <= locked
    }
    if not joined:
        await commit_batch(uow)
        return _Joined()
    identities: dict[UUID, AlbumIdentity] = {}
    for album_id, kept_id in joined.items():
        album = meeting[album_id].album
        if (
            album.release_group_mbid
            and meeting[kept_id].album.release_group_mbid is None
        ):
            identities[kept_id] = AlbumIdentity(
                album_id=kept_id,
                release_group_mbid=album.release_group_mbid,
                album_type=album.album_type,
                secondary_types=album.secondary_types,
                release_date=album.release_date,
            )
    result = await _merge(
        uow,
        joined,
        [one.album for one in meeting.values()],
        {
            album_id: next(e for e in meeting[album_id].editions if e.barcode)
            for album_id in joined
        },
        user_id=user_id,
    )
    await repository.set_identity(list(identities.values()), user_id=user_id)
    _ = await repository.link_credit_artists(
        list(dict.fromkeys(joined.values())), user_id=user_id
    )
    await commit_batch(uow)
    logger.info("Albums joined by barcode", albums=len(joined))
    return result


async def _meeting(
    uow: UnitOfWorkProtocol, barcodes: AbstractSet[str], *, user_id: str
) -> dict[UUID, ShelvedAlbum]:
    """The user's albums with one of the barcodes, and those that these lead to."""
    placement = uow.get_album_placement_repository()
    meeting: dict[UUID, ShelvedAlbum] = {}
    asked: set[str] = set()
    while wanted := barcodes - asked:
        asked |= wanted
        found = await placement.find_by_barcodes(sorted(wanted), user_id=user_id)
        meeting |= {one.album.id: one for one in found}
        barcodes = {e.barcode for one in found for e in one.editions if e.barcode}
    return meeting


async def _map_by_barcode(
    uow: UnitOfWorkProtocol,
    editions: Mapping[UUID, Sequence[AlbumEdition]],
    *,
    user_id: str,
) -> None:
    """Map the editions that only an album's tracks are on, if they are the same product.

    So the album shows the other service, and the next track that is imported from
    there finds it.
    """
    loose: dict[UUID, list[ConnectorAlbum]] = {}
    for album_id, held in editions.items():
        own = {e.record.barcode for e in held if e.is_mapped and e.record.barcode}
        for edition in _service_editions(held):
            if not edition.is_mapped and edition.record.barcode in own:
                loose.setdefault(album_id, []).append(edition.record)
    if not loose:
        return
    present = await uow.get_album_repository().lock(list(loose), user_id=user_id)
    shelved = await uow.get_album_placement_repository().find_by_barcodes(
        sorted({r.barcode for held in loose.values() for r in held if r.barcode}),
        user_id=user_id,
    )
    evidence = calculate_album_confidence("barcode")
    claims = [
        {
            "user_id": user_id,
            "album_id": one.album.id,
            "connector_album_id": record.id,
            "connector_name": record.connector_name,
            "match_method": "direct",
            "confidence": evidence.final_score,
            "confidence_evidence": evidence.as_dict(),
        }
        for one in shelved
        if one.album.id in present
        for record in loose.get(one.album.id, ())
        if is_edition_of(one, record)
    ]
    if claims:
        _ = await uow.get_album_connector_repository().claim_mappings(claims)


async def _merge(
    uow: UnitOfWorkProtocol,
    joined: Mapping[UUID, UUID],
    albums: Iterable[Album],
    evidence: Mapping[UUID, ConnectorAlbum],
    *,
    user_id: str,
) -> _Joined:
    """Join the albums (key) into others (value). ``evidence`` is what led to each.

    The event is what still finds the album at the address of one that is gone.
    One that goes can have an edition that nobody read. The album that stays is due
    then, also when it is outside the batch.
    """
    repository = uow.get_album_repository()
    unread = _unread_editions(
        [album for album in albums if album.id in joined],
        await repository.find_editions(list(joined), user_id=user_id),
    )
    due = {
        joined[album_id]
        for of_service in unread.values()
        for album_ids in of_service.values()
        for album_id in album_ids
    }
    await uow.get_album_placement_repository().merge(joined, user_id=user_id)
    _ = await uow.get_resolution_recorder().record(
        [
            ResolutionDecision(
                event_type="superseded",
                entity_kind="album",
                connector_name=evidence[album_id].connector_name,
                connector_track_id=evidence[album_id].id,
                track_id=album_id,
                payload={"successor_id": str(kept_id)},
            )
            for album_id, kept_id in joined.items()
        ],
        user_id=user_id,
    )
    await repository.mark_due(sorted(due), user_id=user_id)
    return _Joined(joined, frozenset(due))


# ---------------------------------------------------------------------------
# MusicBrainz
# ---------------------------------------------------------------------------


def _question(album: Album, editions: Sequence[AlbumEdition]) -> _Question:
    """The album with what its services call it, which tells an LP from its single.

    Only the mapped editions count: one of an album's tracks can be on a best-of.
    """
    records = [e.record for e in _service_editions(editions) if e.is_mapped]
    return _Question(
        description=evolve(
            describe_album(album),
            formats=frozenset(record.format for record in records if record.format),
        ),
        barcodes=frozenset(record.barcode for record in records if record.barcode),
    )


async def _identify_by_barcode(
    questions: Mapping[UUID, _Question], provider: AlbumEnrichmentProviderProtocol
) -> _Identities:
    """Accept the one group that an album's barcodes lead to.

    An album whose group the search does not have yet is ``unusable``.
    """
    found: dict[UUID, tuple[ReleaseGroup, AlbumEvidence]] = {}
    unanswered: set[UUID] = set()
    unusable: set[UUID] = set()
    barcodes = {code for question in questions.values() for code in question.barcodes}
    if not barcodes:
        return BatchAnswers(found, frozenset(unanswered))
    releases = await provider.find_by_barcode(sorted(barcodes))
    led_to: dict[UUID, ReleaseGroup] = {}
    for album_id, question in questions.items():
        if question.barcodes & releases.unanswered:
            unanswered.add(album_id)
            continue
        hits = [
            hit
            for code in sorted(question.barcodes)
            for hit in releases.found.get(code, ())
        ]
        if group := release_group_by_barcode(question.description, hits):
            led_to[album_id] = group
    if not led_to:
        return BatchAnswers(found, frozenset(unanswered))
    # A release does not state the first release date of its group.
    groups = await provider.get_release_groups([g.mbid for g in led_to.values()])
    for album_id, group in led_to.items():
        if (full := groups.found.get(group.mbid)) is not None:
            found[album_id] = (full, calculate_album_confidence("barcode"))
        elif group.mbid in groups.unanswered:
            unanswered.add(album_id)
        else:
            unusable.add(album_id)
    return BatchAnswers(found, frozenset(unanswered), frozenset(unusable))


async def _identify_by_name(
    questions: Mapping[UUID, _Question], provider: AlbumEnrichmentProviderProtocol
) -> _Identities:
    """Accept the one group that has an album's title and artist.

    Two or more are a tie, and a tie identifies nothing.
    """
    found: dict[UUID, tuple[ReleaseGroup, AlbumEvidence]] = {}
    unanswered: set[UUID] = set()
    evidence = calculate_album_confidence("stripped_title")
    if not create_evaluation_service().should_accept_match(evidence.final_score):
        return BatchAnswers(found, frozenset(unanswered))
    queries = {
        album_id: query
        for album_id, question in questions.items()
        if (query := question.query) is not None
    }
    if not queries:
        return BatchAnswers(found, frozenset(unanswered))
    hits = await provider.search_release_groups(list(queries.values()))
    for album_id, query in queries.items():
        if query in hits.unanswered:
            unanswered.add(album_id)
            continue
        agreeing = agreeing_release_groups(
            questions[album_id].description, hits.found.get(query, ())
        )
        if len(agreeing) == 1:
            found[album_id] = (agreeing[0], evidence)
        elif agreeing:
            logger.info(
                "Album left unidentified: several release groups agree",
                title=query.title,
                release_groups=[group.mbid for group in agreeing],
            )
    return BatchAnswers(found, frozenset(unanswered))


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


async def _write(
    uow: UnitOfWorkProtocol,
    album_ids: Sequence[UUID],
    found: Mapping[UUID, tuple[ReleaseGroup, AlbumEvidence]],
    *,
    unanswered: AbstractSet[UUID],
    user_id: str,
) -> frozenset[UUID]:
    """Write the service records, then the albums, their mappings and joins.

    That is the order that an import takes them in. The albums are locked
    together before the first of them changes, so two batches of one user queue
    up. A join also writes tracks, which an import can hold before it asks for
    an album, so it takes the import's own lock before anything.

    Returns the albums that a join left due.
    """
    if not album_ids:
        return frozenset()
    repository = uow.get_album_repository()
    sharing = await _sharing_a_group(uow, found, user_id=user_id)
    if sharing:
        await uow.get_track_repository().acquire_ingest_lock(user_id)
    records = (
        await uow.get_album_connector_repository().upsert_records(
            MUSICBRAINZ_CONNECTOR,
            [_release_group_record(group) for group, _ in found.values()],
        )
        if found
        else {}
    )
    # Another batch can have joined one of them since it was read.
    present = await repository.lock(
        list(dict.fromkeys([*album_ids, *sharing])), user_id=user_id
    )
    found = {i: match for i, match in found.items() if i in present}
    await repository.set_identity(
        [_identity(album_id, group) for album_id, (group, _) in found.items()],
        user_id=user_id,
    )
    await repository.mark_enriched(
        [i for i in album_ids if i in present and i not in unanswered],
        user_id=user_id,
    )
    joined = await _join(uow, sharing & present, records, user_id=user_id)
    now_on = {i: joined.into.get(i, i) for i in album_ids if i in present}
    _ = await repository.link_credit_artists(
        list(dict.fromkeys(now_on.values())), user_id=user_id
    )
    claims: dict[UUID, Mapping[str, object]] = {}
    for album_id, (group, evidence) in found.items():
        _ = claims.setdefault(
            now_on[album_id],
            {
                "user_id": user_id,
                "album_id": now_on[album_id],
                "connector_album_id": records[group.mbid].id,
                "connector_name": MUSICBRAINZ_CONNECTOR,
                "match_method": "mbid",
                "confidence": evidence.final_score,
                "confidence_evidence": evidence.as_dict(),
            },
        )
    if claims:
        _ = await uow.get_album_connector_repository().claim_mappings(
            list(claims.values())
        )
    return joined.due


async def _sharing_a_group(
    uow: UnitOfWorkProtocol,
    found: Mapping[UUID, tuple[ReleaseGroup, AlbumEvidence]],
    *,
    user_id: str,
) -> set[UUID]:
    """The user's albums that share a release group, with this batch's answers."""
    groups: dict[str, set[UUID]] = {}
    for album_id, (group, _) in found.items():
        groups.setdefault(group.mbid, set()).add(album_id)
    for one in await uow.get_album_placement_repository().find_by_release_groups(
        list(groups), user_id=user_id
    ):
        if one.album.release_group_mbid:
            groups[one.album.release_group_mbid].add(one.album.id)
    return {
        album_id for albums in groups.values() if len(albums) > 1 for album_id in albums
    }


async def _join(
    uow: UnitOfWorkProtocol,
    locked: Collection[UUID],
    groups: Mapping[str, ConnectorAlbum],
    *,
    user_id: str,
) -> _Joined:
    """Join the locked albums that are one work."""
    if not locked:
        return _Joined()
    placement = uow.get_album_placement_repository()
    shelved = [
        one
        for one in await placement.find_by_release_groups(list(groups), user_id=user_id)
        if one.album.id in locked
    ]
    joined = joined_by_release_group(shelved)
    if not joined:
        return _Joined()
    evidence = {
        one.album.id: groups[one.album.release_group_mbid]
        for one in shelved
        if one.album.release_group_mbid
    }
    return await _merge(
        uow, joined, [one.album for one in shelved], evidence, user_id=user_id
    )


def _identity(album_id: UUID, group: ReleaseGroup) -> AlbumIdentity:
    return AlbumIdentity(
        album_id=album_id,
        release_group_mbid=group.mbid,
        album_type=group.album_type,
        secondary_types=group.secondary_types,
        release_date=group.first_release_date,
    )


def _release_group_record(group: ReleaseGroup) -> ConnectorAlbum:
    """The ``connector_albums`` row for a release group."""
    return ConnectorAlbum(
        connector_name=MUSICBRAINZ_CONNECTOR,
        connector_album_identifier=group.mbid,
        title=group.title,
        artists=(),
        family_identifier=group.mbid,
        format=group.album_type,
        raw_metadata={"secondary_types": sorted(group.secondary_types)},
    )


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


async def run_enrich_albums(
    album_ids: Sequence[UUID], *, user_id: str
) -> EnrichAlbumsResult:
    """Fill in a batch of albums via ``execute_use_case``."""
    from src.application.runner import execute_use_case

    command = EnrichAlbumsCommand(user_id=user_id, album_ids=tuple(album_ids))
    return await execute_use_case(
        lambda uow: EnrichAlbumsUseCase().execute(command, uow), user_id=user_id
    )


async def run_enrich_due_albums(
    *,
    user_id: str,
    limit: int | None = None,
    progress_emitter: ProgressEmitter | None = None,
) -> OperationResult:
    """Fill in every library album that is due, or ``limit`` of them."""
    from src.application.runner import execute_use_case

    due = await execute_use_case(
        lambda uow: uow.get_album_repository().list_due_ids(
            user_id=user_id, limit=limit
        ),
        user_id=user_id,
    )
    return await enrich_in_batches(
        "album",
        due,
        partial(run_enrich_albums, user_id=user_id),
        progress_emitter=progress_emitter,
    )
