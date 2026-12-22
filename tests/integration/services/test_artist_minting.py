"""Import mints artists from the ids it already holds (v0.12.1).

A Spotify-shaped ingest through ``TrackResolutionService`` leaves behind
canonical ``artists``, primary ``artist_mappings`` with an ``entity_kind =
'artist'`` accept event, and ``track_artists.artist_id`` filled on the
credits that named them — in the same transaction as the track write and
with no network. A re-ingest is zero-delta; a second track by the same
Spotify artist reuses it; a payload without ids (Apple's ``[None]``) leaves
its credits pending for the enrichment operation.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid7

import pytest
from sqlalchemy import func, select

from src.application.services.track_resolution import TrackResolutionService
from src.config import create_matching_config
from src.domain.entities import (
    ArtistCredit,
    ConnectorArtistCredit,
    ConnectorTrack,
    Track,
)
from src.domain.matching.artist_resolution import ArtistCreditSource
from src.infrastructure.connectors._shared.inward_track_resolver import (
    mint_credit_artists,
)
from src.infrastructure.connectors.lastfm.conversions import LastFMTrackInfo
from src.infrastructure.connectors.lastfm.inward_resolver import LastfmInwardResolver
from src.infrastructure.connectors.spotify.client import SpotifyTracksFetch
from src.infrastructure.connectors.spotify.cross_discovery import (
    SpotifyCrossDiscoveryProvider,
)
from src.infrastructure.connectors.spotify.inward_resolver import (
    SpotifyInwardResolver,
)
from src.infrastructure.connectors.spotify.models import (
    SpotifyArtist,
    SpotifyExternalIds,
)
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistMapping,
    DBConnectorArtist,
    DBResolutionEvent,
    DBTrack,
    DBTrackArtist,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_track, make_spotify_track
from tests.fixtures.tenants import TEST_USER_ID


def _spotify_track(
    identifier: str,
    title: str,
    *artists: tuple[str, str | None],
    isrc: str | None = None,
) -> ConnectorTrack:
    """A payload shaped like ``convert_spotify_track_to_connector``'s output."""
    return ConnectorTrack(
        connector_name="spotify",
        connector_track_identifier=identifier,
        title=title,
        artists=[
            ConnectorArtistCredit(credited_name=name, connector_artist_identifier=aid)
            for name, aid in artists
        ],
        duration_ms=240_000,
        isrc=isrc,
        raw_metadata={
            "id": identifier,
            "name": title,
            "artists": [
                {"id": artist_id, "name": name, "type": "artist"}
                for name, artist_id in artists
            ],
        },
        last_updated=datetime.now(UTC),
        album_identifier=None,
    )


def _musicbrainz_track(identifier: str, title: str) -> ConnectorTrack:
    """A payload shaped like ``convert_musicbrainz_track_to_connector``'s output."""
    return ConnectorTrack(
        connector_name="musicbrainz",
        connector_track_identifier=identifier,
        title=title,
        artists=[
            ConnectorArtistCredit(
                credited_name="Thom Yorke",
                connector_artist_identifier="mb-thom",
                join_phrase=" & ",
            ),
            ConnectorArtistCredit(
                credited_name="PJ Harvey", connector_artist_identifier="mb-pj"
            ),
        ],
        duration_ms=240_000,
        raw_metadata={"id": identifier},
        last_updated=datetime.now(UTC),
        album_identifier=None,
    )


def _tidal_track(
    identifier: str, title: str, artist: tuple[str, str], *, isrc: str | None = None
) -> ConnectorTrack:
    name, artist_id = artist
    return make_connector_track(
        identifier,
        "tidal",
        title=title,
        artist=name,
        connector_artist_identifier=artist_id,
        duration_ms=240_000,
        isrc=isrc,
    )


def _apple_track(identifier: str, title: str, artist: str) -> ConnectorTrack:
    return ConnectorTrack(
        connector_name="apple",
        connector_track_identifier=identifier,
        title=title,
        artists=[ConnectorArtistCredit(credited_name=artist)],
        duration_ms=200_000,
        raw_metadata={"id": identifier, "artistName": artist},
        last_updated=datetime.now(UTC),
        album_identifier=None,
    )


async def _artists(session, user_id: str) -> dict[str, UUID]:
    rows = await session.execute(
        select(DBArtist.name, DBArtist.id).where(DBArtist.user_id == user_id)
    )
    return dict(rows.all())


async def _track_count(session, user_id: str) -> int:
    return (
        await session.execute(
            select(func.count()).select_from(DBTrack).where(DBTrack.user_id == user_id)
        )
    ).scalar_one()


async def _mappings(
    session, user_id: str
) -> list[tuple[UUID, str, str, bool, datetime]]:
    rows = await session.execute(
        select(
            DBArtistMapping.artist_id,
            DBConnectorArtist.connector_artist_identifier,
            DBArtistMapping.match_method,
            DBArtistMapping.is_primary,
            DBArtistMapping.last_seen_at,
        )
        .join(
            DBConnectorArtist,
            DBConnectorArtist.id == DBArtistMapping.connector_artist_id,
        )
        .where(DBArtistMapping.user_id == user_id)
        .order_by(DBConnectorArtist.connector_artist_identifier)
    )
    return [tuple(row) for row in rows]


async def _credits(session, track_id: UUID) -> list[tuple[int, str, UUID | None]]:
    rows = await session.execute(
        select(
            DBTrackArtist.position, DBTrackArtist.credited_name, DBTrackArtist.artist_id
        )
        .where(DBTrackArtist.track_id == track_id)
        .order_by(DBTrackArtist.position)
    )
    return [tuple(row) for row in rows]


async def _join_phrases(session, track_id: UUID) -> list[str | None]:
    rows = await session.execute(
        select(DBTrackArtist.join_phrase)
        .where(DBTrackArtist.track_id == track_id)
        .order_by(DBTrackArtist.position)
    )
    return list(rows.scalars().all())


async def _connector_artist_ids(session, connector: str) -> set[str]:
    rows = await session.execute(
        select(DBConnectorArtist.connector_artist_identifier).where(
            DBConnectorArtist.connector_name == connector
        )
    )
    return set(rows.scalars().all())


async def _artist_events(session, user_id: str) -> int:
    return (
        await session.execute(
            select(func.count())
            .select_from(DBResolutionEvent)
            .where(
                DBResolutionEvent.user_id == user_id,
                DBResolutionEvent.entity_kind == "artist",
                DBResolutionEvent.event_type == "accepted",
            )
        )
    ).scalar_one()


class TestSpotifyIngestMints:
    async def test_ingest_creates_artists_mappings_and_fills_credits(self, db_session):
        user_id = TEST_USER_ID
        service = TrackResolutionService()

        (track,) = await service.ingest(
            "spotify",
            [
                _spotify_track(
                    "sp-t1", "Odessa", ("Caribou", "sp-a1"), ("Koushik", "sp-a2")
                )
            ],
            get_unit_of_work(db_session),
            user_id=user_id,
        )

        artists = await _artists(db_session, user_id)
        assert set(artists) == {"Caribou", "Koushik"}
        assert await _mappings(db_session, user_id) == [
            (artists["Caribou"], "sp-a1", "direct", True, _any_datetime()),
            (artists["Koushik"], "sp-a2", "direct", True, _any_datetime()),
        ]
        assert await _credits(db_session, track.id) == [
            (0, "Caribou", artists["Caribou"]),
            (1, "Koushik", artists["Koushik"]),
        ]
        assert await _artist_events(db_session, user_id) == 2
        # The connector-track writer stored the records the minter mapped.
        assert {"sp-a1", "sp-a2"} <= await _connector_artist_ids(db_session, "spotify")

    async def test_a_musicbrainz_join_phrase_reaches_the_canonical_credits(
        self, db_session
    ):
        user_id = TEST_USER_ID

        (track,) = await TrackResolutionService().ingest(
            "musicbrainz",
            [_musicbrainz_track("mb-r1", "Black Swan")],
            get_unit_of_work(db_session),
            user_id=user_id,
        )

        artists = await _artists(db_session, user_id)
        assert set(artists) == {"Thom Yorke", "PJ Harvey"}
        assert await _credits(db_session, track.id) == [
            (0, "Thom Yorke", artists["Thom Yorke"]),
            (1, "PJ Harvey", artists["PJ Harvey"]),
        ]
        assert await _join_phrases(db_session, track.id) == [" & ", None]

    async def test_reingest_is_zero_delta(self, db_session):
        user_id = TEST_USER_ID
        service = TrackResolutionService()
        payload = _spotify_track("sp-t1", "Odessa", ("Caribou", "sp-a1"))

        _ = await service.ingest(
            "spotify", [payload], get_unit_of_work(db_session), user_id=user_id
        )
        before_artists = await _artists(db_session, user_id)
        before_mappings = await _mappings(db_session, user_id)
        before_events = await _artist_events(db_session, user_id)

        (track,) = await service.ingest(
            "spotify", [payload], get_unit_of_work(db_session), user_id=user_id
        )

        assert await _artists(db_session, user_id) == before_artists
        # Every credit already carries its artist id, so the fast path never
        # opens the minting pass: no row moves, ``last_seen_at`` included.
        assert await _mappings(db_session, user_id) == before_mappings
        assert await _artist_events(db_session, user_id) == before_events
        assert await _credits(db_session, track.id) == [
            (0, "Caribou", before_artists["Caribou"])
        ]

    async def test_a_second_track_by_the_same_artist_reuses_it(self, db_session):
        user_id = TEST_USER_ID
        service = TrackResolutionService()
        _ = await service.ingest(
            "spotify",
            [_spotify_track("sp-t1", "Odessa", ("Caribou", "sp-a1"))],
            get_unit_of_work(db_session),
            user_id=user_id,
        )

        (second,) = await service.ingest(
            "spotify",
            [_spotify_track("sp-t2", "Sun", ("Caribou", "sp-a1"))],
            get_unit_of_work(db_session),
            user_id=user_id,
        )

        artists = await _artists(db_session, user_id)
        assert list(artists) == ["Caribou"]
        assert len(await _mappings(db_session, user_id)) == 1
        assert await _credits(db_session, second.id) == [
            (0, "Caribou", artists["Caribou"])
        ]
        assert await _artist_events(db_session, user_id) == 1

    async def test_a_reencounter_heals_a_credit_left_without_an_id(self, db_session):
        """The backfill's rows carry no ids; the next import fills them."""
        user_id = TEST_USER_ID
        service = TrackResolutionService()
        payload = _spotify_track("sp-t1", "Odessa", ("Caribou", "sp-a1"))
        (track,) = await service.ingest(
            "spotify", [payload], get_unit_of_work(db_session), user_id=user_id
        )
        _ = await db_session.execute(
            DBTrackArtist.__table__
            .update()
            .where(DBTrackArtist.track_id == track.id)
            .values(artist_id=None)
        )

        _ = await service.ingest(
            "spotify", [payload], get_unit_of_work(db_session), user_id=user_id
        )

        artists = await _artists(db_session, user_id)
        assert await _credits(db_session, track.id) == [
            (0, "Caribou", artists["Caribou"])
        ]


class TestFullyLinkedCanonicals:
    """A canonical whose every credit names an artist owes the minter nothing."""

    @pytest.mark.parametrize("tidal_isrc", ["USFULL000001", None])
    async def test_a_new_service_id_on_a_linked_track_creates_no_artist(
        self, db_session, captured_sql: list[str], tidal_isrc: str | None
    ):
        """Reused by ISRC, or by name when the payload states none."""
        user_id = TEST_USER_ID
        service = TrackResolutionService()
        (linked,) = await service.ingest(
            "spotify",
            [
                _spotify_track(
                    "sp-f1", "Odessa", ("Caribou", "sp-f1"), isrc="USFULL000001"
                )
            ],
            get_unit_of_work(db_session),
            user_id=user_id,
        )
        artists = await _artists(db_session, user_id)
        mappings = await _mappings(db_session, user_id)
        db_session.expire_all()
        captured_sql.clear()

        (reused,) = await service.ingest(
            "tidal",
            [_tidal_track("td-f1", "Odessa", ("Caribou", "td-f1"), isrc=tidal_isrc)],
            get_unit_of_work(db_session),
            user_id=user_id,
        )
        minting = [sql for sql in captured_sql if "artist_mappings" in sql]

        assert reused.id == linked.id
        assert await _artists(db_session, user_id) == artists
        assert await _mappings(db_session, user_id) == mappings
        assert minting == []

    async def test_a_mixed_batch_mints_only_for_the_unlinked_track(self, db_session):
        user_id = TEST_USER_ID
        service = TrackResolutionService()
        _ = await service.ingest(
            "spotify",
            [
                _spotify_track(
                    "sp-g1", "Odessa", ("Caribou", "sp-g1"), isrc="USFULL000002"
                )
            ],
            get_unit_of_work(db_session),
            user_id=user_id,
        )
        db_session.expire_all()

        _, fresh = await service.ingest(
            "tidal",
            [
                _tidal_track(
                    "td-g1", "Odessa", ("Caribou", "td-g1"), isrc="USFULL000002"
                ),
                _tidal_track("td-g2", "Awake", ("Tycho", "td-g2"), isrc="USFULL000003"),
            ],
            get_unit_of_work(db_session),
            user_id=user_id,
        )

        assert [
            identifier for _, identifier, *_ in await _mappings(db_session, user_id)
        ] == [
            "sp-g1",
            "td-g2",
        ]
        artists = await _artists(db_session, user_id)
        assert await _credits(db_session, fresh.id) == [(0, "Tycho", artists["Tycho"])]

    async def test_an_inward_resolver_batch_costs_no_query(
        self, db_session, captured_sql: list[str]
    ):
        user_id = TEST_USER_ID
        linked = Track(
            title="Odessa",
            artists=[ArtistCredit(credited_name="Caribou", artist_id=uuid7())],
            user_id=user_id,
        )
        captured_sql.clear()

        await mint_credit_artists(
            "tidal",
            [
                ArtistCreditSource(
                    "td-h1",
                    _tidal_track("td-h1", "Odessa", ("Caribou", "td-h1")).artists,
                )
            ],
            {"td-h1": linked},
            get_unit_of_work(db_session),
            user_id=user_id,
            config=create_matching_config(),
        )

        assert captured_sql == []

    async def test_a_spotify_play_reusing_a_linked_track_by_name(self, db_session):
        user_id = TEST_USER_ID
        _ = await TrackResolutionService().ingest(
            "tidal",
            [_tidal_track("td-i1", "Odessa", ("Caribou", "td-i1"))],
            get_unit_of_work(db_session),
            user_id=user_id,
        )
        artists = await _artists(db_session, user_id)
        db_session.expire_all()
        connector = AsyncMock()
        connector.get_tracks_by_ids.return_value = SpotifyTracksFetch(
            tracks={
                "sp-i1": make_spotify_track(
                    "sp-i1",
                    "Odessa",
                    artists=[SpotifyArtist(id="sp-i1", name="Caribou")],
                )
            }
        )

        _, metrics = await SpotifyInwardResolver(
            spotify_connector=connector
        ).resolve_to_canonical_tracks(
            ["sp-i1"], get_unit_of_work(db_session), user_id=user_id
        )

        assert metrics.failed == 0
        assert await _track_count(db_session, user_id) == 1
        assert await _artists(db_session, user_id) == artists

    async def test_a_lastfm_scrobble_discovering_a_linked_track(self, db_session):
        """The scrobble's Spotify match reuses the track that owns its ISRC."""
        user_id = TEST_USER_ID
        # "- Live" keeps the name lookup from answering before the discovery.
        _ = await TrackResolutionService().ingest(
            "tidal",
            [
                _tidal_track(
                    "td-j1", "Odessa - Live", ("Caribou", "td-j1"), isrc="USFULL000004"
                )
            ],
            get_unit_of_work(db_session),
            user_id=user_id,
        )
        artists = await _artists(db_session, user_id)
        db_session.expire_all()
        lastfm = AsyncMock()
        lastfm.get_track_info_comprehensive.return_value = LastFMTrackInfo(
            lastfm_title="Odessa",
            lastfm_artist_name="Caribou",
            lastfm_url="https://www.last.fm/music/Caribou/_/Odessa",
            lastfm_duration=240_000,
        )
        spotify = AsyncMock()
        spotify.connector_name = "spotify"
        spotify.search_track.return_value = [
            make_spotify_track(
                "sp-j1",
                "Odessa",
                artists=[SpotifyArtist(id="sp-j1", name="Caribou")],
                external_ids=SpotifyExternalIds(isrc="USFULL000004"),
            )
        ]

        _ = await LastfmInwardResolver(
            lastfm_client=lastfm,
            cross_discovery=SpotifyCrossDiscoveryProvider(spotify_connector=spotify),
        ).resolve_to_canonical_tracks(
            ["caribou::odessa"], get_unit_of_work(db_session), user_id=user_id
        )

        assert await _track_count(db_session, user_id) == 1
        assert await _artists(db_session, user_id) == artists


class TestPayloadsWithoutIds:
    async def test_apple_credits_stay_pending(self, db_session):
        user_id = TEST_USER_ID

        (track,) = await TrackResolutionService().ingest(
            "apple",
            [_apple_track("ap-1", "Awake", "Tycho")],
            get_unit_of_work(db_session),
            user_id=user_id,
        )

        assert await _artists(db_session, user_id) == {}
        assert await _mappings(db_session, user_id) == []
        assert await _credits(db_session, track.id) == [(0, "Tycho", None)]

    async def test_various_artists_is_never_minted(self, db_session):
        user_id = TEST_USER_ID

        (track,) = await TrackResolutionService().ingest(
            "spotify",
            [
                _spotify_track(
                    "sp-t1", "Mix", ("Various Artists", "sp-va"), ("Tycho", "sp-a3")
                )
            ],
            get_unit_of_work(db_session),
            user_id=user_id,
        )

        artists = await _artists(db_session, user_id)
        assert list(artists) == ["Tycho"]
        assert await _credits(db_session, track.id) == [
            (0, "Various Artists", None),
            (1, "Tycho", artists["Tycho"]),
        ]


class _AnyDatetime:
    def __eq__(self, other: object) -> bool:
        return isinstance(other, datetime)

    def __hash__(self) -> int:
        return hash(_AnyDatetime)


def _any_datetime() -> _AnyDatetime:
    return _AnyDatetime()
