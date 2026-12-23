"""Identify canonical albums against MusicBrainz, and fill in what they lack.

An import mints an album from a track payload, which states no release group,
no barcode, and for an older library no cover or track position. This run is
the slow half. ``enrichment_run`` owns the loop. This module supplies the album
recipe.

**Identify.** A track matched by its ISRC stores the MusicBrainz release it is
on. When several of the album's tracks are on one that has the album's title,
one lookup states its release group. Otherwise the album is searched by title
and artist. Either way, a group counts only when its title and primary credit
agree exactly with the album's.

**Fill.** Every album in a window that has a Spotify id gets its cover, its
barcode, its tracks' positions, and links for its credits, identified or not.
A Spotify fault costs only that.

**Resume.** ``albums.enriched_at`` is the marker. A run sets it on every album
it looked at, whatever it found, so each run takes the next albums in line. An
album that MusicBrainz or Spotify did not answer for gets an earlier mark, which
makes it due again a day later.

A release group is a reference, not a key: two canonical albums may share one.
Both keep the identity, and only the first may map it.
"""

from collections.abc import Awaitable, Mapping, Sequence, Set as AbstractSet
from datetime import UTC, datetime, timedelta
from typing import ClassVar, Final
from uuid import UUID

from attrs import define, field

from src.application.connector_protocols import AlbumPayloadConnector
from src.application.use_cases._shared.connector_resolver import (
    resolve_album_payload_connector,
)
from src.application.use_cases._shared.enrichment_run import (
    MUSICBRAINZ,
    Identified,
    MappingClaim,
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
from src.domain.matching.album_enrichment import (
    AlbumEnrichmentProviderProtocol,
    AlbumPayload,
    Release,
    ReleaseGroup,
)
from src.domain.matching.album_resolution import (
    agreeing_release_groups,
    describe_album,
    titles_agree,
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
from src.domain.repositories.connector import ConnectorRepositoryProtocol
from src.domain.repositories.uow import UnitOfWorkProtocol

# How soon an album is due again when a service did not answer for it.
_RETRY_AFTER: Final = timedelta(days=1)


@define(frozen=True, slots=True)
class EnrichAlbumsCommand:
    """Selectors for one album-enrichment pass."""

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
                connectors=uow.get_album_connector_repository(),
                tracks=uow.get_connector_repository(),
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
        for key, count, label in (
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
    # Two editions of one work are two albums on one release group.
    shares_mbids: ClassVar[bool] = True

    provider: AlbumEnrichmentProviderProtocol
    uow: UnitOfWorkProtocol
    albums: AlbumRepositoryProtocol
    connectors: AlbumConnectorRepositoryProtocol
    tracks: ConnectorRepositoryProtocol
    editions_read: int = 0
    # Track positions filled.
    filled: int = 0
    # The service albums each candidate is on, read with the candidates.
    _editions: Mapping[UUID, Sequence[AlbumEdition]] = field(
        init=False, factory=dict[UUID, Sequence[AlbumEdition]]
    )
    # The stored release that led to an album's release group.
    _releases: dict[UUID, Release] = field(init=False, factory=dict[UUID, Release])
    # What Spotify said about the window in progress.
    _payloads: Sequence[AlbumPayload] = field(init=False, default=())
    # The window's albums that a service did not answer for, and their mark.
    _unanswered: AbstractSet[UUID] = field(init=False, default=frozenset[UUID]())
    _retry_mark: datetime | None = field(init=False, default=None)

    async def candidates(
        self, *, user_id: str, older_than: datetime, limit: int
    ) -> Sequence[Album]:
        due = await self.albums.list_needing_enrichment(
            user_id=user_id,
            older_than=older_than,
            limit=limit,
        )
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

    async def search(self, entity: Album) -> Sequence[ReleaseGroup]:
        """The group of the release its tracks are on, else the search hits."""
        described = describe_album(entity)
        if described.primary_artist is None:
            return ()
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
        if not agreeing_release_groups(describe_album(entity), [hit]):
            return None
        return calculate_album_confidence(
            "release_group" if entity.id in self._releases else "stripped_title"
        )

    async def complete(
        self, window: Sequence[Album], unanswered: AbstractSet[UUID]
    ) -> Sequence[str]:
        """Read the window's Spotify albums. An album can be on several."""
        self._payloads = ()
        self._unanswered = unanswered
        on_spotify = [
            (album.id, edition.record.connector_album_identifier)
            for album in window
            for edition in self._editions.get(album.id, ())
            if edition.record.connector_name == SPOTIFY_CONNECTOR
        ]
        if not on_spotify:
            return ()
        # Until Spotify answers, and still so if this raises.
        self._unanswered = unanswered | {album_id for album_id, _ in on_spotify}
        source: AlbumPayloadConnector = resolve_album_payload_connector(
            SPOTIFY_CONNECTOR, self.uow
        )
        payloads = await source.get_album_payloads([
            identifier for _, identifier in on_spotify
        ])
        self._unanswered = unanswered | {
            album_id
            for album_id, identifier in on_spotify
            if identifier in payloads.unanswered
        }
        self._payloads = list(payloads.found.values())
        self.editions_read += len(payloads.found)
        if not payloads.unanswered:
            return ()
        return [f"Spotify did not answer for {len(payloads.unanswered)} album(s)"]

    def preview(self, identified: Sequence[Identified[Album, ReleaseGroup]]) -> int:
        """Every identified album claims its release group."""
        return len(identified)

    async def write(
        self,
        identified: Sequence[Identified[Album, ReleaseGroup]],
        unresolved: Sequence[UUID],
        *,
        user_id: str,
    ) -> WindowWrites[Album]:
        """Write the service records, the positions, then the albums themselves.

        The global tables go first, then the albums, then their credits: the
        order that an import takes them in. The albums are locked together
        before the first of them changes, so two runs of one user queue up.
        """
        window = [*(found.entity.id for found in identified), *unresolved]
        placed = 0
        groups = await self._write_release_groups(identified)
        if self._payloads:
            placed = await self.tracks.store_album_payloads(
                SPOTIFY_CONNECTOR, self._payloads
            )
        await self.albums.lock(window, user_id=user_id)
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
        await self.mark_visited(window, user_id=user_id)
        _ = await self.albums.link_credit_artists(window, user_id=user_id)
        return WindowWrites(
            claims=[
                MappingClaim(
                    entity=found.entity,
                    service=MUSICBRAINZ,
                    identifier=found.lookup.mbid,
                    record_id=groups[found.lookup.mbid].id,
                    match_method="mbid",
                    evidence=found.evidence,
                )
                for found in identified
            ],
            filled=placed,
        )

    async def mark_visited(self, entity_ids: Sequence[UUID], *, user_id: str) -> None:
        """Mark the albums enriched, the unanswered ones as of an earlier time."""
        await self.albums.mark_enriched(
            [i for i in entity_ids if i not in self._unanswered], user_id=user_id
        )
        if again := [i for i in entity_ids if i in self._unanswered]:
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
