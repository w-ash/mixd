"""Identify canonical albums against MusicBrainz, and fill in what they lack.

An import mints an album from a track payload, which states no release group,
no barcode, and for an older library no cover or track position. This run is
the slow half. ``enrichment_run`` owns the loop. This module supplies the album
recipe.

**Place.** A run starts with the user's tracks that are on no album. It mints
albums for them as an import does, so a run alone completes a library. It ends
with the tracks that only name an album, when more albums can be told by name.

**Correct.** An album credited by a guess, from the user's own tracks on it,
takes the credit that its primary edition states. That comes before the search,
which needs the right artist, and the format to tell an LP from its single.

**Identify.** A track matched by its ISRC stores the MusicBrainz release it is
on. When several of the album's tracks are on one that has the album's title,
one lookup states its release group. Otherwise the album is searched by title
and artist. Either way, a group counts only when its title and primary credit
agree exactly with the album's.

**Fill.** Every album in a window that has a Spotify id gets its cover, its
barcode, its tracks' positions, and links for its credits, identified or not.
A Spotify fault costs only that.

**Resume.** ``albums.enriched_at`` is the marker. A run sets it on every album
it looked at, whatever it found, so a run that was cut off is continued by the
next one. An
album that MusicBrainz or Spotify did not answer for gets an earlier mark, which
makes it due again a day later.

**Join.** Two of the user's albums on one release group become the one that the
user has had for longest, if their own tracks prove the group or nothing speaks
against it: see ``joined_by_release_group``. Those that stay apart keep the
identity, and only the first maps it.
"""

from collections.abc import (
    Awaitable,
    Collection,
    Iterator,
    Mapping,
    Sequence,
    Set as AbstractSet,
)
from datetime import UTC, datetime, timedelta
from typing import ClassVar, Final
from uuid import UUID

from attrs import define, evolve, field

from src.application.connector_protocols import AlbumPayloadConnector
from src.application.use_cases._shared.album_placement import (
    place_library_tracks,
    place_library_tracks_by_name,
)
from src.application.use_cases._shared.connector_resolver import (
    resolve_album_payload_connector,
)
from src.application.use_cases._shared.enrichment_run import (
    MUSICBRAINZ,
    Identified,
    MappingClaim,
    Prepared,
    WindowWrites,
    run_enrichment,
)
from src.config.constants import BusinessLimits, SpotifyConstants
from src.domain.entities.album import Album, ConnectorAlbum
from src.domain.entities.operations import OperationResult
from src.domain.entities.playlist import SPOTIFY_CONNECTOR
from src.domain.entities.progress import ProgressEmitter
from src.domain.entities.resolution_event import EntityKind
from src.domain.entities.shared import JsonDict
from src.domain.entities.track import ConnectorArtistCredit
from src.domain.matching.album_enrichment import (
    AlbumEnrichmentProviderProtocol,
    AlbumPayload,
    AlbumPayloads,
    Release,
    ReleaseGroup,
)
from src.domain.matching.album_resolution import (
    AlbumDescription,
    agreeing_release_groups,
    describe_album,
    joined_by_release_group,
    titles_agree,
    with_stated_credit,
    work_title,
)
from src.domain.matching.levelled_confidence import calculate_album_confidence
from src.domain.matching.types import AlbumEvidence
from src.domain.repositories.album import (
    AlbumConnectorRepositoryProtocol,
    AlbumEdition,
    AlbumIdentity,
    AlbumRepositoryProtocol,
)
from src.domain.repositories.album_placement import AlbumPlacementRepositoryProtocol
from src.domain.repositories.connector import ConnectorRepositoryProtocol
from src.domain.repositories.resolution import ResolutionDecision
from src.domain.repositories.uow import UnitOfWorkProtocol

# How soon an album is due again when a service did not answer for it.
_RETRY_AFTER: Final = timedelta(days=1)


@define(frozen=True, slots=True)
class EnrichAlbumsCommand:
    """Selectors for one album-enrichment pass. No ``limit`` means all that is due."""

    user_id: str
    limit: int | None = None
    refresh_older_than_days: int = 30
    dry_run: bool = False


@define(frozen=True, slots=True)
class EnrichAlbumsResult:
    """Enrichment outcome. Every count rides in ``result.summary_metrics``."""

    result: OperationResult


@define(slots=True)
class EnrichAlbumsUseCase:
    """Resolve canonical albums to MusicBrainz and complete them from Spotify."""

    async def execute(
        self,
        command: EnrichAlbumsCommand,
        uow: UnitOfWorkProtocol,
        progress_emitter: ProgressEmitter | None = None,
    ) -> EnrichAlbumsResult:
        """Run one enrichment pass over the albums due for it."""
        async with uow:
            recipe = _AlbumRecipe(
                provider=uow.get_album_enrichment_provider(),
                uow=uow,
                albums=uow.get_album_repository(),
                placement=uow.get_album_placement_repository(),
                connectors=uow.get_album_connector_repository(),
                tracks=uow.get_connector_repository(),
            )
            placed = (
                0
                if command.dry_run
                else await place_library_tracks(uow, user_id=command.user_id)
            )
            result = await run_enrichment(
                recipe,
                uow,
                user_id=command.user_id,
                limit=command.limit,
                older_than=datetime.now(UTC)
                - timedelta(days=command.refresh_older_than_days),
                dry_run=command.dry_run,
                progress_emitter=progress_emitter,
            )
            if not command.dry_run:
                placed += await place_library_tracks_by_name(
                    uow, user_id=command.user_id
                )
        for key, count, label in (
            ("tracks_on_albums", placed, "Tracks Put on Albums"),
            ("editions_read", recipe.editions_read, "Spotify Editions Read"),
            ("tracks_placed", recipe.filled, "Track Positions Filled"),
        ):
            result.summary_metrics.add(key, count, label, significance=2)
        return EnrichAlbumsResult(result=result)


@define(slots=True)
class _AlbumRecipe:
    """The album half of an enrichment run."""

    kind: ClassVar[EntityKind] = "album"
    # One Spotify call holds this many ids, and most albums have one.
    window_size: ClassVar[int] = SpotifyConstants.ALBUMS_BATCH_SIZE
    # An LP and the single that has its title can end on one release group.
    shares_mbids: ClassVar[bool] = True

    provider: AlbumEnrichmentProviderProtocol
    uow: UnitOfWorkProtocol
    albums: AlbumRepositoryProtocol
    placement: AlbumPlacementRepositoryProtocol
    connectors: AlbumConnectorRepositoryProtocol
    tracks: ConnectorRepositoryProtocol
    editions_read: int = 0
    # Track positions filled.
    filled: int = 0
    # The service albums each candidate is on, read with each batch of them.
    _editions: Mapping[UUID, Sequence[AlbumEdition]] = field(
        init=False, factory=dict[UUID, Sequence[AlbumEdition]]
    )
    # The stored release that led to an album's release group, for one batch.
    _releases: dict[UUID, Release] = field(init=False, factory=dict[UUID, Release])
    # What Spotify said about the window in progress, by album identifier.
    _payloads: Mapping[str, AlbumPayload] = field(
        init=False, factory=dict[str, AlbumPayload]
    )
    # The window's albums whose stored credit is not the one they are given.
    _corrected: Mapping[UUID, Album] = field(init=False, factory=dict[UUID, Album])
    # The window's albums that Spotify did not answer for, and their mark.
    _unfilled: AbstractSet[UUID] = field(init=False, default=frozenset[UUID]())
    _retry_mark: datetime | None = field(init=False, default=None)

    def count_due(self, *, user_id: str, older_than: datetime) -> Awaitable[int]:
        return self.albums.count_needing_enrichment(
            user_id=user_id, older_than=older_than
        )

    async def candidates(
        self,
        *,
        user_id: str,
        older_than: datetime,
        limit: int,
        excluding: Collection[UUID],
    ) -> Sequence[Album]:
        due = await self.albums.list_needing_enrichment(
            user_id=user_id, older_than=older_than, limit=limit, excluding=excluding
        )
        self._releases = {}
        # Never in the future, which would make the album due later, not sooner.
        self._retry_mark = min(older_than + _RETRY_AFTER, datetime.now(UTC))
        self._editions = await self.albums.find_editions(
            [album.id for album in due], user_id=user_id
        )
        return due

    def label(self, entity: Album) -> str:
        return entity.title

    def mbid_of(self, entity: Album) -> str | None:
        return entity.release_group_mbid

    async def search(self, entity: Album) -> Sequence[ReleaseGroup] | None:
        """The group of the release its tracks are on, else the search hits."""
        described = self._described(entity)
        if described.primary_artist is None:
            return None
        if (stored := self._stored_release(entity)) is not None:
            release = await self.provider.lookup_release(stored)
            if release and agreeing_release_groups(described, [release.group]):
                self._releases[entity.id] = release
                return (release.group,)
        return await self.provider.search_release_groups(
            work_title(entity.title), described.primary_artist
        )

    def lookup(self, mbid: str) -> Awaitable[ReleaseGroup | None]:
        return self.provider.lookup_release_group(mbid)

    def anchor_evidence(self) -> AlbumEvidence:
        return calculate_album_confidence("release_group")

    def agree(self, entity: Album, hit: ReleaseGroup) -> AlbumEvidence | None:
        """Evidence when the group's title and primary credit are the album's."""
        if not agreeing_release_groups(self._described(entity), [hit]):
            return None
        return calculate_album_confidence(
            "release_group" if entity.id in self._releases else "stripped_title"
        )

    async def prepare(self, window: Sequence[Album]) -> Prepared[Album]:
        """Read the window's Spotify albums, and correct the credits they state.

        An album can be on several.
        """
        self._payloads = {}
        self._corrected = {}
        on_spotify = [
            (album.id, edition.record.connector_album_identifier)
            for album in window
            for edition in self._editions.get(album.id, ())
            if edition.record.connector_name == SPOTIFY_CONNECTOR
        ]
        # Until Spotify answers, and still so if this raises.
        self._unfilled = {album_id for album_id, _ in on_spotify}
        payloads = AlbumPayloads()
        if on_spotify:
            source: AlbumPayloadConnector = resolve_album_payload_connector(
                SPOTIFY_CONNECTOR, self.uow
            )
            payloads = await source.get_album_payloads([
                identifier for _, identifier in on_spotify
            ])
        self._unfilled = {
            album_id
            for album_id, identifier in on_spotify
            if identifier in payloads.unanswered
        }
        self._payloads = payloads.found
        self.editions_read += len(payloads.found)
        prepared = [
            with_stated_credit(album, self._stated_credit(album)) for album in window
        ]
        self._corrected = {
            after.id: after
            for before, after in zip(window, prepared, strict=True)
            if after is not before
        }
        return Prepared(
            prepared,
            [f"Spotify did not answer for {len(payloads.unanswered)} album(s)"]
            if payloads.unanswered
            else (),
        )

    def _service_editions(self, album: Album) -> Iterator[tuple[ConnectorAlbum, bool]]:
        """The album's service editions, as Spotify has just stated them.

        The one with the most of its tracks first, with whether it is primary.
        """
        for edition in self._editions.get(album.id, ()):
            record = edition.record
            if record.connector_name == MUSICBRAINZ:
                continue
            if record.connector_name == SPOTIFY_CONNECTOR:
                payload = self._payloads.get(record.connector_album_identifier)
                record = payload.record if payload else record
            yield record, edition.is_primary

    def _described(self, album: Album) -> AlbumDescription:
        """The album as MusicBrainz is asked about it, with its services' formats."""
        return evolve(
            describe_album(album),
            formats=frozenset(
                record.format
                for record, _ in self._service_editions(album)
                if record.format
            ),
        )

    def _stated_credit(self, album: Album) -> Sequence[ConnectorArtistCredit]:
        """What the primary edition with the most of its tracks says it is by."""
        return next(
            (
                record.artists
                for record, is_primary in self._service_editions(album)
                if is_primary and record.artists
            ),
            (),
        )

    def preview(self, identified: Sequence[Identified[Album, ReleaseGroup]]) -> int:
        """Every identified album claims its release group."""
        return len(identified)

    async def write(
        self,
        identified: Sequence[Identified[Album, ReleaseGroup]],
        unresolved: Sequence[UUID],
        *,
        unanswered: AbstractSet[UUID],
        user_id: str,
    ) -> WindowWrites[Album]:
        """Write the service records, the positions, then the albums themselves.

        The global tables go first, then the albums, their mappings, and their
        tracks: the order that an import takes them in. The albums are locked
        together before the first of them changes, so two runs of one user
        queue up. A join also writes tracks, which an import can hold before it
        asks for an album, so it takes the import's own lock before anything.
        """
        sharing = await self._sharing_a_group(identified, user_id=user_id)
        if sharing:
            await self.uow.get_track_repository().acquire_ingest_lock(user_id)
        placed = 0
        groups = await self._write_release_groups(identified)
        if self._payloads:
            placed = await self.tracks.store_album_payloads(
                SPOTIFY_CONNECTOR, list(self._payloads.values())
            )
        window = [*(found.entity.id for found in identified), *unresolved]
        # An earlier window, or another run, can have joined one of them.
        present = await self.albums.lock(
            [*window, *(sharing - {*window})], user_id=user_id
        )
        window = [album_id for album_id in window if album_id in present]
        identified = [found for found in identified if found.entity.id in present]
        if corrected := [
            album for album_id, album in self._corrected.items() if album_id in present
        ]:
            await self.albums.set_credits(corrected, user_id=user_id)
        await self.albums.set_identity(
            [
                AlbumIdentity(
                    album_id=found.entity.id,
                    release_group_mbid=found.lookup.mbid,
                    album_type=found.lookup.album_type,
                    secondary_types=found.lookup.secondary_types,
                    release_date=found.lookup.first_release_date,
                )
                for found in identified
            ],
            user_id=user_id,
        )
        await self.mark_visited(window, unanswered=unanswered, user_id=user_id)
        kept = (
            await self._join(sharing & present, groups, user_id=user_id)
            if sharing
            else {}
        )
        _ = await self.albums.link_credit_artists(
            list(
                dict.fromkeys(
                    kept[album_id].id if album_id in kept else album_id
                    for album_id in window
                )
            ),
            user_id=user_id,
        )
        claims: dict[UUID, MappingClaim[Album]] = {}
        for found in identified:
            entity = kept.get(found.entity.id, found.entity)
            _ = claims.setdefault(
                entity.id,
                MappingClaim(
                    entity=entity,
                    service=MUSICBRAINZ,
                    identifier=found.lookup.mbid,
                    record_id=groups[found.lookup.mbid].id,
                    match_method="mbid",
                    evidence=found.evidence,
                ),
            )
        return WindowWrites(
            claims=list(claims.values()), filled=placed, joined=len(kept)
        )

    async def _sharing_a_group(
        self,
        identified: Sequence[Identified[Album, ReleaseGroup]],
        *,
        user_id: str,
    ) -> set[UUID]:
        """The user's albums that share a release group, with this window's answers."""
        groups: dict[str, set[UUID]] = {}
        for found in identified:
            groups.setdefault(found.lookup.mbid, set()).add(found.entity.id)
        for one in await self.placement.find_by_release_groups(
            list(groups), user_id=user_id
        ):
            if one.album.release_group_mbid:
                groups[one.album.release_group_mbid].add(one.album.id)
        return {
            album_id
            for albums in groups.values()
            if len(albums) > 1
            for album_id in albums
        }

    async def _join(
        self,
        locked: AbstractSet[UUID],
        groups: Mapping[str, ConnectorAlbum],
        *,
        user_id: str,
    ) -> dict[UUID, Album]:
        """Join the locked albums that are one work; return what each became.

        The event is what still finds the album at the address of one that is
        gone.
        """
        shelved = [
            one
            for one in await self.placement.find_by_release_groups(
                list(groups), user_id=user_id
            )
            if one.album.id in locked
        ]
        joined = joined_by_release_group(shelved)
        if not joined:
            return {}
        await self.placement.merge(joined, user_id=user_id)
        albums = {one.album.id: one.album for one in shelved}
        _ = await self.uow.get_resolution_recorder().record(
            [
                ResolutionDecision(
                    event_type="superseded",
                    entity_kind="album",
                    connector_name=MUSICBRAINZ,
                    connector_track_id=groups[
                        albums[album_id].release_group_mbid or ""
                    ].id,
                    track_id=album_id,
                    payload={"successor_id": str(kept_id)},
                )
                for album_id, kept_id in joined.items()
            ],
            user_id=user_id,
        )
        return {album_id: albums[kept_id] for album_id, kept_id in joined.items()}

    async def mark_visited(
        self,
        entity_ids: Sequence[UUID],
        *,
        unanswered: AbstractSet[UUID],
        user_id: str,
    ) -> None:
        """Mark the albums enriched, the unanswered ones as of an earlier time."""
        due_again = unanswered | self._unfilled
        await self.albums.mark_enriched(
            [i for i in entity_ids if i not in due_again], user_id=user_id
        )
        if again := [i for i in entity_ids if i in due_again]:
            await self.albums.mark_enriched(again, user_id=user_id, at=self._retry_mark)

    def _stored_release(self, album: Album) -> str | None:
        """The MusicBrainz release of this title that most of its tracks are on.

        The match path stores one of the releases a recording is on, which can
        be a compilation. Its title says so before a request is spent. It can
        also be the title track's single, which has the album's own title, so
        one track is not enough to tell the two apart: the search is, because
        it returns both and ties.
        """
        return next(
            (
                edition.record.connector_album_identifier
                for edition in self._editions.get(album.id, ())
                if edition.record.connector_name == MUSICBRAINZ
                and edition.tracks > 1
                and titles_agree(edition.record.title, album.title)
            ),
            None,
        )

    async def _write_release_groups(
        self, identified: Sequence[Identified[Album, ReleaseGroup]]
    ) -> dict[str, ConnectorAlbum]:
        """Store the groups, and say which group each release they came from is in."""
        if not identified:
            return {}
        groups = await self.connectors.upsert_records(
            MUSICBRAINZ, [_release_group_record(found.lookup) for found in identified]
        )
        releases = [
            _release_record(self._releases[found.entity.id])
            for found in identified
            if found.entity.id in self._releases
        ]
        if releases:
            _ = await self.connectors.ensure_records(MUSICBRAINZ, releases)
        return groups


def _release_group_record(group: ReleaseGroup) -> ConnectorAlbum:
    """The ``connector_albums`` row for a release group.

    ``urls`` holds the group's pages elsewhere, its Discogs master among them.
    A group that no lookup stated has none to give, and leaves out the key so
    that the stored pages stay.
    """
    raw_metadata: JsonDict = {
        "album_type": group.album_type,
        "secondary_types": sorted(group.secondary_types),
    }
    if group.urls is not None:
        raw_metadata["urls"] = list(group.urls)
    return ConnectorAlbum(
        connector_name=MUSICBRAINZ,
        connector_album_identifier=group.mbid,
        title=group.title,
        artists=(),
        family_identifier=group.mbid,
        raw_metadata=raw_metadata,
    )


def _release_record(release: Release) -> ConnectorAlbum:
    """The ``connector_albums`` row for a release, filed under its group."""
    return ConnectorAlbum(
        connector_name=MUSICBRAINZ,
        connector_album_identifier=release.mbid,
        title=release.title,
        artists=(),
        family_identifier=release.group.mbid,
        barcode=release.barcode,
    )


async def run_enrich_albums(
    *,
    user_id: str,
    limit: int | None = None,
    refresh_older_than_days: int = 30,
    dry_run: bool = False,
    progress_emitter: ProgressEmitter | None = None,
) -> EnrichAlbumsResult:
    """Convenience wrapper mirroring ``run_enrich_artists`` for CLI, API and chat."""
    from src.application.runner import execute_use_case

    command = EnrichAlbumsCommand(
        user_id=user_id,
        limit=limit,
        refresh_older_than_days=refresh_older_than_days,
        dry_run=dry_run,
    )
    return await execute_use_case(
        lambda uow: EnrichAlbumsUseCase().execute(
            command, uow, progress_emitter=progress_emitter
        ),
        user_id=user_id,
        statement_timeout=BusinessLimits.BULK_IMPORT_STATEMENT_TIMEOUT,
    )
