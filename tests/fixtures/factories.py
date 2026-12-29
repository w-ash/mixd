"""Domain entity factory functions for tests.

Plain functions (not pytest fixtures) that build domain entities with sensible
defaults and keyword overrides. Import these instead of defining local
``_make_track`` / ``_make_connector_track`` helpers in each test file.

Usage::

    from tests.fixtures.factories import make_track, make_connector_track

    track = make_track(title="Creep", artist="Radiohead")
    ct = make_connector_track("sp_123")
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import json
from pathlib import Path
from uuid import UUID, uuid7

import attrs

from src.domain.entities.album import Album
from src.domain.entities.artist import Artist, ArtistAlias, ConnectorArtist
from src.domain.entities.operations import ConnectorTrackPlay
from src.domain.entities.playlist import (
    ConnectorPlaylist,
    ConnectorPlaylistItem,
    Playlist,
    PlaylistEntry,
)
from src.domain.entities.preference import PreferenceEvent, TrackPreference
from src.domain.entities.tag import TagEvent, TrackTag
from src.domain.entities.track import (
    ArtistCredit,
    ConnectorArtistCredit,
    ConnectorTrack,
    Track,
    TrackLike,
)
from src.domain.entities.workflow import Workflow, WorkflowDef, WorkflowTaskDef
from src.domain.repositories.artist import ArtistProfile
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors.apple.models import (
    AppleMusicPlayParams,
    AppleMusicSong,
    AppleMusicSongAttributes,
)
from src.infrastructure.connectors.spotify.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyTrack,
)
from src.infrastructure.connectors.tidal.oas_models import (
    JsonApiDocument,
    JsonApiResource,
    TidalAlbumAttributes,
    TidalAlbumResource,
    TidalArtistAttributes,
    TidalArtistResource,
    TidalManyRelationship,
    TidalSingleRelationship,
    TidalTrackAttributes,
    TidalTrackRelationships,
    TidalTrackResource,
)
from tests.fixtures.tenants import TEST_USER_ID

# ---------------------------------------------------------------------------
# Track factories
# ---------------------------------------------------------------------------


def nonexistent_id() -> str:
    """Random UUID string for not-found test cases."""
    return str(uuid7())


def make_track(
    id: UUID | None = None,
    title: str = "Test Track",
    artist: str = "Test Artist",
    user_id: str = TEST_USER_ID,
    **kwargs,
) -> Track:
    """Build a :class:`Track` with sensible defaults.

    Any extra ``kwargs`` are forwarded to the ``Track`` constructor, so you can
    set ``duration_ms``, ``isrc``, ``connector_track_identifiers``, etc.
    """
    if id is None:
        id = uuid7()
    kwargs.setdefault("artists", [ArtistCredit(credited_name=artist)])
    return Track(id=id, title=title, user_id=user_id, **kwargs)


def make_tracks(count: int = 3, user_id: str = TEST_USER_ID, **kwargs) -> list[Track]:
    """Build *count* tracks with unique UUIDs."""
    return [
        make_track(title=f"Track {i}", artist=f"Artist {i}", user_id=user_id, **kwargs)
        for i in range(1, count + 1)
    ]


def make_persisted_track(**kwargs) -> Track:
    """Build a Track as if already persisted (version=1).

    Use for domain/workflow tests that pass tracks through ``require_database_tracks``
    or other invariants expecting persisted entities. Integration tests exercising
    ``save_track`` should use ``make_track`` (version=0) instead.
    """
    kwargs.setdefault("version", 1)
    return make_track(**kwargs)


def make_track_like(
    track_id: UUID | None = None,
    service: str = "spotify",
    user_id: str = TEST_USER_ID,
    **kwargs,
) -> TrackLike:
    """Build a :class:`TrackLike` with sensible defaults."""
    if track_id is None:
        track_id = uuid7()
    return TrackLike(track_id=track_id, service=service, user_id=user_id, **kwargs)


# ---------------------------------------------------------------------------
# SpotifyTrack factories (Pydantic model for API responses)
# ---------------------------------------------------------------------------


def make_spotify_track(
    spotify_id: str = "test_spotify_id",
    name: str = "Test Song",
    artist_name: str = "Test Artist",
    album_name: str = "Test Album",
    duration_ms: int = 240000,
    **kwargs,
) -> SpotifyTrack:
    """Build a :class:`SpotifyTrack` Pydantic model with sensible defaults.

    Any extra ``kwargs`` are forwarded to the ``SpotifyTrack`` constructor.
    """
    kwargs.setdefault("artists", [SpotifyArtist(name=artist_name)])
    kwargs.setdefault("album", SpotifyAlbum(name=album_name))
    return SpotifyTrack(id=spotify_id, name=name, duration_ms=duration_ms, **kwargs)


# ---------------------------------------------------------------------------
# AppleMusicSong factories (Pydantic model for API responses)
#
# Shape verified against the live API (probe 2026-08-22): catalog songs carry
# isrc + durationInMillis reliably, and playParams are {id, kind} only —
# catalog_id here exercises the dormant library-resource divergence (v0.13).
# ---------------------------------------------------------------------------


def make_apple_song(
    song_id: str = "1613600188",
    name: str = "Test Song",
    artist: str = "Test Artist",
    album: str = "Test Album",
    duration_ms: int = 200_000,
    isrc: str | None = "USUM72309818",
    catalog_id: str | None = None,
    release_date: str | None = "2023-01-01",
) -> AppleMusicSong:
    """Build an :class:`AppleMusicSong` catalog resource with sensible defaults.

    ``catalog_id`` populates ``playParams.catalogId`` (successor-id divergence
    when it differs from ``song_id``); omitted, the song carries no playParams.
    """
    play_params = (
        AppleMusicPlayParams(id=song_id, catalog_id=catalog_id)
        if catalog_id is not None
        else None
    )
    return AppleMusicSong(
        id=song_id,
        attributes=AppleMusicSongAttributes(
            name=name,
            artist_name=artist,
            album_name=album,
            duration_in_millis=duration_ms,
            isrc=isrc,
            release_date=release_date,
            play_params=play_params,
        ),
    )


# ---------------------------------------------------------------------------
# Discogs wire-payload factories (plain dicts — the pre-validation shape)
# ---------------------------------------------------------------------------


def make_discogs_release(
    title: str = "Rio",
    *,
    release_id: int = 249504,
    instance_id: int = 1,
    year: int = 1982,
    artists: list[dict[str, str]] | None = None,
    labels: list[dict[str, str]] | None = None,
    formats: list[dict[str, object]] | None = None,
    date_added: str = "2026-08-01T10:00:00-07:00",
    **extra: object,
) -> dict[str, object]:
    """Raw Discogs collection-release payload with sensible defaults.

    Extra keyword arguments land as additional top-level keys (``rating=4``).
    """
    return {
        "id": release_id,
        "instance_id": instance_id,
        "date_added": date_added,
        "basic_information": {
            "id": release_id,
            "title": title,
            "year": year,
            "artists": artists
            if artists is not None
            else [{"name": "Duran Duran", "anv": "", "join": ""}],
            "labels": labels
            if labels is not None
            else [{"name": "EMI", "catno": "EMC 3411"}],
            "formats": formats
            if formats is not None
            else [{"name": "Vinyl", "qty": "1", "descriptions": ["LP", "Album"]}],
        },
        **extra,
    }


def make_discogs_collection_page(
    releases: list[dict[str, object]] | None = None,
    *,
    page: int = 1,
    pages: int = 1,
    per_page: int = 100,
    items: int | None = None,
) -> dict[str, object]:
    """Raw Discogs collection page envelope around ``releases``.

    ``items`` defaults to ``len(releases)``; a ``next`` URL appears exactly
    when ``page < pages`` (the wire signal pagination loops follow).
    """
    release_list = releases if releases is not None else []
    urls: dict[str, object] = (
        {"next": f"https://api.discogs.com/x?page={page + 1}"} if page < pages else {}
    )
    return {
        "pagination": {
            "page": page,
            "pages": pages,
            "per_page": per_page,
            "items": items if items is not None else len(release_list),
            "urls": urls,
        },
        "releases": release_list,
    }


def make_tidal_track_resource(
    track_id: str = "12345",
    title: str = "Test Song",
    isrc: str | None = "USUM72309818",
    duration: str = "PT3M20S",
    replacement_id: str | None = None,
    artist_ids: tuple[str, ...] = (),
    album_ids: tuple[str, ...] = (),
) -> TidalTrackResource:
    """Build a :class:`TidalTrackResource` wire shape with sensible defaults.

    ``duration`` is the ISO-8601 string Tidal serves (default 200s, matching
    the apple factory's 200_000ms). ``replacement_id`` populates the
    platform-asserted successor relationship; ``artist_ids`` the ordered
    artists relationship linkage (names ride ``included`` — see
    :func:`make_tidal_track_document`); ``album_ids`` the albums linkage.
    """
    relationships = None
    if replacement_id is not None or artist_ids or album_ids:
        relationships = TidalTrackRelationships(
            replacement=TidalSingleRelationship(
                data=JsonApiResource(id=replacement_id, type="tracks")
            )
            if replacement_id is not None
            else None,
            artists=TidalManyRelationship(
                data=[JsonApiResource(id=aid, type="artists") for aid in artist_ids]
            )
            if artist_ids
            else None,
            albums=TidalManyRelationship(
                data=[JsonApiResource(id=aid, type="albums") for aid in album_ids]
            )
            if album_ids
            else None,
        )
    return TidalTrackResource(
        id=track_id,
        type="tracks",
        attributes=TidalTrackAttributes(title=title, isrc=isrc, duration=duration),
        relationships=relationships,
    )


def make_tidal_track_document(
    track_id: str = "12345",
    title: str = "Test Song",
    isrc: str | None = "USUM72309818",
    duration: str = "PT3M20S",
    artists: tuple[str, ...] = ("Test Artist",),
    replacement_id: str | None = None,
    album_ids: tuple[str, ...] = (),
    album_titles: tuple[str, ...] = (),
) -> JsonApiDocument[TidalTrackResource]:
    """Build the ``GET /tracks/{id}?include=artists,albums,replacement`` document.

    Artist names land as side-loaded ``included`` artist resources with the
    track's ordered ``artists`` relationship pointing at them, exactly as the
    wire delivers them. ``album_titles`` side-loads an album resource for each
    of the first ``album_ids``.
    """
    artist_ids = tuple(f"artist-{i}" for i in range(len(artists)))
    resource = make_tidal_track_resource(
        track_id=track_id,
        title=title,
        isrc=isrc,
        duration=duration,
        replacement_id=replacement_id,
        artist_ids=artist_ids,
        album_ids=album_ids,
    )
    included: list[TidalArtistResource | TidalAlbumResource | JsonApiResource] = [
        *(
            TidalArtistResource(
                id=aid, type="artists", attributes=TidalArtistAttributes(name=name)
            )
            for aid, name in zip(artist_ids, artists, strict=True)
        ),
        *(
            TidalAlbumResource(
                id=aid, type="albums", attributes=TidalAlbumAttributes(title=album)
            )
            for aid, album in zip(album_ids, album_titles, strict=False)
        ),
    ]
    return JsonApiDocument[TidalTrackResource](data=resource, included=included)


# ---------------------------------------------------------------------------
# ConnectorTrack factories
# ---------------------------------------------------------------------------


def make_connector_track(
    identifier: str,
    connector_name: str = "spotify",
    *,
    title: str | None = None,
    artist: str = "Test Artist",
    connector_artist_identifier: str | None = None,
    album_identifier: str | None = None,
    **kwargs,
) -> ConnectorTrack:
    """Build a :class:`ConnectorTrack` with one credit.

    ``connector_artist_identifier`` is the service's own id for that credit;
    ``None`` is a credit the service named without an id.
    """
    return ConnectorTrack(
        connector_name=connector_name,
        connector_track_identifier=identifier,
        title=title or f"Song {identifier}",
        artists=[
            ConnectorArtistCredit(
                credited_name=artist,
                connector_artist_identifier=connector_artist_identifier,
            )
        ],
        album_identifier=album_identifier,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Artist factories
# ---------------------------------------------------------------------------


def make_artist(
    name: str = "Test Artist",
    user_id: str = TEST_USER_ID,
    **kwargs,
) -> Artist:
    """Build an :class:`Artist` with sensible defaults."""
    return Artist(name=name, user_id=user_id, **kwargs)


def make_artist_profile(artist: Artist | None = None, **kwargs) -> ArtistProfile:
    """Build an :class:`ArtistProfile`: an artist with no library song unless told."""
    kwargs.setdefault("disambiguation", None)
    kwargs.setdefault("track_count", 0)
    kwargs.setdefault("play_count", 0)
    kwargs.setdefault("example_title", None)
    return ArtistProfile(artist=artist or make_artist(), **kwargs)


def make_album(
    title: str = "Test Album",
    artist: str = "Test Artist",
    user_id: str = TEST_USER_ID,
    **kwargs,
) -> Album:
    """Build an :class:`Album` with sensible defaults."""
    kwargs.setdefault("artists", [ArtistCredit(credited_name=artist)])
    return Album(title=title, user_id=user_id, **kwargs)


def make_connector_artist(
    identifier: str,
    connector_name: str = "spotify",
    *,
    name: str | None = None,
    **kwargs,
) -> ConnectorArtist:
    """Build a :class:`ConnectorArtist`."""
    return ConnectorArtist(
        connector_name=connector_name,
        connector_artist_identifier=identifier,
        name=name or f"Artist {identifier}",
        **kwargs,
    )


TEED = "TEED"
FULL_NAME = "Totally Enormous Extinct Dinosaurs"


async def seed_aliases(
    uow: UnitOfWorkProtocol,
    *names: str,
    mbid: str = "c6b4a0e6-8e38-4aa6-9f9d-1b1f1ba1c1a1",
    primary: str = TEED,
) -> None:
    """Cache one MusicBrainz artist, primary name ``primary``, under ``names``."""
    stored = await uow.get_artist_connector_repository().upsert_records(
        "musicbrainz",
        [make_connector_artist(mbid, connector_name="musicbrainz", name=primary)],
    )
    (connector_artist,) = stored.values()
    _ = await uow.get_artist_alias_repository().replace_aliases(
        [connector_artist.id],
        [
            ArtistAlias(
                connector_artist_id=connector_artist.id,
                name=name,
                is_primary=name == primary,
                fetched_at=datetime.now(UTC),
            )
            for name in names
        ],
    )


async def put_in_library(
    uow: UnitOfWorkProtocol, *track_ids: UUID, user_id: str = TEST_USER_ID
) -> None:
    """Bring tracks into the user's library with a tag, and no play or like."""
    _ = await uow.get_tag_repository().add_tags(
        [
            make_track_tag(track_id=track_id, tag="kept", user_id=user_id)
            for track_id in track_ids
        ],
        user_id=user_id,
    )


def make_artist_credit(
    credited_name: str = "Test Artist",
    **kwargs,
) -> ArtistCredit:
    """Build one :class:`ArtistCredit` — the credited spelling plus optional identity."""
    return ArtistCredit(credited_name=credited_name, **kwargs)


# ---------------------------------------------------------------------------
# Playlist factories
# ---------------------------------------------------------------------------


def make_playlist(
    id: UUID | None = None,
    name: str = "Test Playlist",
    tracks: list[Track] | None = None,
    user_id: str = TEST_USER_ID,
    **kwargs,
) -> Playlist:
    """Build a :class:`Playlist` via ``from_tracklist``.

    *tracks* defaults to a single track so the playlist is non-empty.
    """
    if id is None:
        id = uuid7()
    tracks = tracks if tracks is not None else [make_track(user_id=user_id)]
    playlist = Playlist.from_tracklist(
        name=name, tracklist=tracks, user_id=user_id, **kwargs
    )
    return attrs.evolve(playlist, id=id)


def make_playlist_with_entries(
    id: UUID | None = None,
    track_ids: list[UUID] | None = None,
    name: str = "Test Playlist",
    user_id: str = TEST_USER_ID,
) -> Playlist:
    """Build a :class:`Playlist` with explicit :class:`PlaylistEntry` objects."""
    if id is None:
        id = uuid7()
    ids = track_ids or [uuid7(), uuid7(), uuid7()]
    entries = [
        PlaylistEntry(
            track=make_track(id=tid, user_id=user_id),
            added_at=datetime(2024, 1, 1, tzinfo=UTC),
        )
        for tid in ids
    ]
    return Playlist(id=id, name=name, user_id=user_id, entries=entries)


# ---------------------------------------------------------------------------
# Play factories
# ---------------------------------------------------------------------------


def make_connector_play(**facts) -> ConnectorTrackPlay:
    """Build a ledger row, by default under the id that its service gives a song."""
    metadata = facts.get("service_metadata") or {}
    facts.setdefault(
        "connector_track_identifier",
        metadata.get("track_uri")
        or metadata.get("song_id")
        or f"{facts['artist_name']}::{facts['track_name']}",
    )
    return ConnectorTrackPlay(**facts)


# ---------------------------------------------------------------------------
# ConnectorPlaylist factories
# ---------------------------------------------------------------------------


def make_connector_playlist_item(
    identifier: str,
    position: int = 0,
    **kwargs,
) -> ConnectorPlaylistItem:
    """Build a :class:`ConnectorPlaylistItem`."""
    return ConnectorPlaylistItem(
        connector_track_identifier=identifier,
        position=position,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Workflow factories
# ---------------------------------------------------------------------------


def make_workflow_def(
    id: str = "test-workflow",
    name: str = "Test Workflow",
    tasks: list[WorkflowTaskDef] | None = None,
    **kwargs,
) -> WorkflowDef:
    """Build a :class:`WorkflowDef` with sensible defaults."""
    if tasks is None:
        tasks = [
            WorkflowTaskDef(
                id="source",
                type="source.played_tracks",
                config={"service": "spotify"},
            ),
        ]
    return WorkflowDef(id=id, name=name, tasks=tasks, **kwargs)


def make_workflow(
    id: UUID | None = None,
    definition: WorkflowDef | None = None,
    user_id: str = TEST_USER_ID,
    **kwargs,
) -> Workflow:
    """Build a :class:`Workflow` with sensible defaults."""
    if id is None:
        id = uuid7()
    return Workflow(
        id=id,
        definition=definition or make_workflow_def(),
        user_id=user_id,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# ConnectorPlaylist factories
# ---------------------------------------------------------------------------


def make_connector_playlist(
    items: list[ConnectorPlaylistItem] | None = None,
    connector_name: str = "spotify",
    **kwargs,
) -> ConnectorPlaylist:
    """Build a :class:`ConnectorPlaylist`."""
    kwargs.setdefault("connector_playlist_identifier", "playlist_1")
    kwargs.setdefault("name", "Test Playlist")
    return ConnectorPlaylist(
        connector_name=connector_name,
        items=items or [],
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Preference factories
# ---------------------------------------------------------------------------


def make_track_preference(
    track_id: UUID | None = None,
    state: str = "yah",
    source: str = "manual",
    user_id: str = TEST_USER_ID,
    preferred_at: datetime | None = None,
    **kwargs,
) -> TrackPreference:
    """Build a :class:`TrackPreference` with sensible defaults."""
    return TrackPreference(
        track_id=track_id or uuid7(),
        state=state,  # type: ignore[arg-type]
        source=source,  # type: ignore[arg-type]
        user_id=user_id,
        preferred_at=preferred_at or datetime.now(UTC),
        **kwargs,
    )


def make_preference_event(
    track_id: UUID | None = None,
    old_state: str | None = None,
    new_state: str = "yah",
    source: str = "manual",
    user_id: str = TEST_USER_ID,
    preferred_at: datetime | None = None,
    **kwargs,
) -> PreferenceEvent:
    """Build a :class:`PreferenceEvent` with sensible defaults."""
    return PreferenceEvent(
        track_id=track_id or uuid7(),
        old_state=old_state,  # type: ignore[arg-type]
        new_state=new_state,  # type: ignore[arg-type]
        source=source,  # type: ignore[arg-type]
        user_id=user_id,
        preferred_at=preferred_at or datetime.now(UTC),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Tag factories
# ---------------------------------------------------------------------------


def make_track_tag(
    tag: str = "mood:chill",
    track_id: UUID | None = None,
    source: str = "manual",
    user_id: str = TEST_USER_ID,
    tagged_at: datetime | None = None,
    **kwargs,
) -> TrackTag:
    """Build a :class:`TrackTag` via ``TrackTag.create`` (with normalization)."""
    return TrackTag.create(
        user_id=user_id,
        track_id=track_id or uuid7(),
        raw_tag=tag,
        tagged_at=tagged_at or datetime.now(UTC),
        source=source,  # type: ignore[arg-type]
        **kwargs,
    )


def make_tag_event(
    tag: str = "mood:chill",
    action: str = "add",
    track_id: UUID | None = None,
    source: str = "manual",
    user_id: str = TEST_USER_ID,
    tagged_at: datetime | None = None,
    **kwargs,
) -> TagEvent:
    """Build a :class:`TagEvent` with sensible defaults."""
    return TagEvent(
        track_id=track_id or uuid7(),
        tag=tag,
        action=action,  # type: ignore[arg-type]
        source=source,  # type: ignore[arg-type]
        user_id=user_id,
        tagged_at=tagged_at or datetime.now(UTC),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# OperationRun factories (v0.7.7)
# ---------------------------------------------------------------------------


def make_operation_run(
    user_id: str = TEST_USER_ID,
    operation_type: str = "import_spotify_playlists",
    status: str = "running",
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    counts: dict | None = None,
    issues: list | None = None,
    **kwargs,
):
    """Build an :class:`OperationRun` with sensible defaults.

    Imports lazily so the factory module doesn't pull in the entity at
    import time (matches the convention used by other v0.7.x factories).
    """
    from src.domain.entities.operation_run import OperationRun

    return OperationRun(
        user_id=user_id,
        operation_type=operation_type,
        status=status,  # type: ignore[arg-type]
        started_at=started_at or datetime.now(UTC),
        ended_at=ended_at,
        counts=counts if counts is not None else {},
        issues=issues if issues is not None else [],
        **kwargs,
    )


async def discover_one(provider, probe_track, artist_name, track_name, uow, *, user_id):
    """Run one cross-discovery question through the batch-first API.

    Test convenience: production code calls ``discover_batch`` with real
    batches; tests asking a single question wrap it here.
    """
    from src.domain.matching.protocols import DiscoveryRequest

    outcomes = await provider.discover_batch(
        [
            DiscoveryRequest(
                probe_track=probe_track,
                artist_name=artist_name,
                track_name=track_name,
            )
        ],
        uow,
        user_id=user_id,
    )
    return outcomes[0]


# ---------------------------------------------------------------------------
# Spotify export files
# ---------------------------------------------------------------------------


def write_spotify_export(
    file_path: Path,
    *,
    track_id: str = "2374M0fQpWi3dLnB54qaLX",
    title: str = "Achilles Last Stand",
    artist: str = "Led Zeppelin",
    album: str = "Presence",
    ms_played: int = 214_000,
    played_at: Sequence[str] = ("2024-04-02T19:21:07Z", "2024-04-03T19:21:07Z"),
) -> Path:
    """Write a minimal but real Spotify GDPR export: full plays of one track."""
    _ = file_path.write_text(
        json.dumps([
            {
                "ts": ts,
                "spotify_track_uri": f"spotify:track:{track_id}",
                "master_metadata_track_name": title,
                "master_metadata_album_artist_name": artist,
                "master_metadata_album_album_name": album,
                "ms_played": ms_played,
                "platform": "ios",
                "conn_country": "GB",
                "reason_start": "trackdone",
                "reason_end": "trackdone",
                "shuffle": False,
                "skipped": False,
                "offline": False,
                "incognito_mode": False,
            }
            for ts in played_at
        ]),
        encoding="utf-8",
    )
    return file_path
