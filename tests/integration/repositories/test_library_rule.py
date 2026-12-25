"""The library rule on every read that shows a user their library.

A track is in the library with a counted play, a like, a playlist entry, a
preference or a tag. The tests add and remove each kind of evidence, and check
that the listings, the counts, what is due for a lookup and the dashboard agree.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities import Album, Artist, ArtistCredit
from src.domain.repositories.track import PlayFilters
from src.infrastructure.persistence.database.models import (
    DBPlaylist,
    DBPlaylistTrack,
    DBTrack,
    DBTrackLike,
    DBTrackMapping,
    DBTrackPreference,
    DBTrackTag,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_track, seed_db_connector_track, seed_db_track
from tests.fixtures.tenants import PREDICATE, TEST_USER_ID

type Evidence = Callable[[AsyncSession, UUID, str], Awaitable[None]]

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


async def _play(session: AsyncSession, track_id: UUID, _user_id: str) -> None:
    await session.execute(
        update(DBTrack).where(DBTrack.id == track_id).values(play_count=1)
    )


async def _like(session: AsyncSession, track_id: UUID, user_id: str) -> None:
    session.add(
        DBTrackLike(user_id=user_id, track_id=track_id, service="lastfm", liked_at=_NOW)
    )
    await session.flush()


async def _playlist(session: AsyncSession, track_id: UUID, user_id: str) -> None:
    playlist = DBPlaylist(user_id=user_id, name="Mine", track_count=1)
    session.add(playlist)
    await session.flush()
    session.add(
        DBPlaylistTrack(playlist_id=playlist.id, track_id=track_id, sort_key="a0")
    )
    await session.flush()


async def _dislike(session: AsyncSession, track_id: UUID, user_id: str) -> None:
    session.add(
        DBTrackPreference(
            user_id=user_id,
            track_id=track_id,
            state="nah",
            source="manual",
            preferred_at=_NOW,
        )
    )
    await session.flush()


async def _tag(session: AsyncSession, track_id: UUID, user_id: str) -> None:
    session.add(
        DBTrackTag(
            user_id=user_id,
            track_id=track_id,
            tag="chill",
            value="chill",
            source="manual",
            tagged_at=_NOW,
        )
    )
    await session.flush()


async def _map(session: AsyncSession, track_id: UUID, service: str) -> None:
    record = await seed_db_connector_track(session, connector_name=service)
    session.add(
        DBTrackMapping(
            user_id=TEST_USER_ID,
            track_id=track_id,
            connector_track_id=record.id,
            connector_name=service,
            match_method="direct_import",
            confidence=100,
            is_primary=True,
        )
    )
    await session.flush()


async def _remove_all(session: AsyncSession, track_id: UUID) -> None:
    """Take the one piece of evidence away, whichever it was."""
    await session.execute(
        update(DBTrack).where(DBTrack.id == track_id).values(play_count=0)
    )
    for table in (DBTrackLike, DBPlaylistTrack, DBTrackPreference, DBTrackTag):
        await session.execute(delete(table).where(table.track_id == track_id))


_EVERY_KIND = pytest.mark.parametrize(
    "evidence", [_play, _like, _playlist, _dislike, _tag]
)


async def _titles(uow, library: str, **filters: object) -> list[str]:
    page = await uow.get_track_repository().list_tracks(
        user_id=TEST_USER_ID, library=library, sort_by="title_asc", **filters
    )
    assert page["total"] == len(page["tracks"])
    return [track.title for track in page["tracks"]]


class TestTracks:
    @_EVERY_KIND
    async def test_each_kind_of_evidence_brings_a_track_in_and_its_loss_takes_it_out(
        self, db_session, evidence: Evidence
    ):
        uow = get_unit_of_work(db_session)
        song = await seed_db_track(db_session, title="Song")
        await seed_db_track(db_session, title="Outside")
        assert await _titles(uow, "in") == []

        await evidence(db_session, song.id, TEST_USER_ID)

        assert await _titles(uow, "in") == ["Song"]
        assert await _titles(uow, "out") == ["Outside"]
        assert await _titles(uow, "all") == ["Outside", "Song"]

        await _remove_all(db_session, song.id)

        assert await _titles(uow, "in") == []
        assert await _titles(uow, "out") == ["Outside", "Song"]

    @pytest.mark.owner_role(PREDICATE)
    @pytest.mark.parametrize("evidence", [_like, _playlist, _dislike, _tag])
    async def test_another_users_evidence_does_not_count(
        self, db_session, evidence: Evidence
    ):
        uow = get_unit_of_work(db_session)
        song = await seed_db_track(db_session, title="Song")

        await evidence(db_session, song.id, "a-stranger")

        assert await _titles(uow, "in") == []
        assert await _titles(uow, "out") == ["Song"]

    async def test_a_listing_names_the_tracks_outside_the_library(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_track_repository()
        played = await seed_db_track(db_session, title="Played", play_count=1)
        outside = await seed_db_track(db_session, title="Outside")

        marked = {
            library: (await repo.list_tracks(user_id=TEST_USER_ID, library=library))[
                "outside_library_ids"
            ]
            for library in ("in", "out", "all")
        }

        assert marked == {"in": set(), "out": {outside.id}, "all": {outside.id}}
        assert await repo.find_outside_library_ids(
            [played.id, outside.id], user_id=TEST_USER_ID
        ) == {outside.id}

    async def test_a_playlist_entry_that_matches_no_track_hides_nothing(
        self, db_session
    ):
        uow = get_unit_of_work(db_session)
        await seed_db_track(db_session, title="Outside")
        playlist = DBPlaylist(user_id=TEST_USER_ID, name="Mine", track_count=1)
        db_session.add(playlist)
        await db_session.flush()
        db_session.add(
            DBPlaylistTrack(
                playlist_id=playlist.id,
                track_id=None,
                unresolved_metadata={"title": "A local file"},
                sort_key="a0",
            )
        )
        await db_session.flush()

        assert await _titles(uow, "out") == ["Outside"]
        assert await _titles(uow, "in") == []

    async def test_never_played_leaves_out_the_tracks_outside_the_library(
        self, db_session
    ):
        uow = get_unit_of_work(db_session)
        await seed_db_track(db_session, title="Played", play_count=1)
        await seed_db_track(db_session, title="Outside")
        liked = await seed_db_track(db_session, title="Liked")
        await _like(db_session, liked.id, TEST_USER_ID)

        never_played = PlayFilters(never_played=True)

        assert await _titles(uow, "in", play_filters=never_played) == ["Liked"]

    async def test_the_pages_the_total_and_the_facets_agree(self, db_session):
        repo = get_unit_of_work(db_session).get_track_repository()
        for index in range(3):
            played = await seed_db_track(
                db_session, title=f"Played {index}", play_count=1
            )
            outside = await seed_db_track(db_session, title=f"Outside {index}")
            for track in (played, outside):
                await _map(db_session, track.id, "spotify")
        await _like(db_session, played.id, TEST_USER_ID)

        first = await repo.list_tracks(
            user_id=TEST_USER_ID, sort_by="title_asc", limit=2, include_facets=True
        )
        value, last_id = first["next_page_key"]
        second = await repo.list_tracks(
            user_id=TEST_USER_ID,
            sort_by="title_asc",
            limit=2,
            after_value=value,
            after_id=last_id,
        )

        pages = [[t.title for t in page["tracks"]] for page in (first, second)]
        assert pages == [["Played 0", "Played 1"], ["Played 2"]]
        assert (first["total"], second["next_page_key"]) == (3, None)
        assert first["facets"] == {
            "preference": {"unrated": 3},
            "liked": {"true": 1, "false": 2},
            "connector": {"spotify": 3},
        }


async def _credited_track(
    uow, session: AsyncSession, title: str, artist: Artist, *, plays: int
) -> UUID:
    (track,) = await uow.get_track_repository().save_tracks([
        make_track(
            title=title,
            user_id=TEST_USER_ID,
            artists=[ArtistCredit(credited_name=artist.name, artist_id=artist.id)],
        )
    ])
    await session.execute(
        update(DBTrack).where(DBTrack.id == track.id).values(play_count=plays)
    )
    return track.id


@pytest.fixture
async def shelf(db_session):
    """Two artists, each with one album.

    "Mixed" has a track with 5 plays and one outside the library. "Outside" has
    only one outside the library.
    """
    uow = get_unit_of_work(db_session)
    artists = {name: Artist(name=name, user_id=TEST_USER_ID) for name in _SHELF}
    albums = {
        name: Album(
            title=name,
            user_id=TEST_USER_ID,
            artists=[ArtistCredit(credited_name=name, artist_id=artists[name].id)],
        )
        for name in _SHELF
    }
    await uow.get_artist_repository().save_artists([*artists.values()])
    await uow.get_album_repository().save_albums([*albums.values()])
    for name, plays in _SHELF.items():
        track_ids = [
            await _credited_track(
                uow, db_session, f"{name} {count}", artists[name], plays=count
            )
            for count in plays
        ]
        await uow.get_album_repository().set_track_albums(
            dict.fromkeys(track_ids, albums[name].id), user_id=TEST_USER_ID
        )
    return uow, artists, albums


_SHELF = {"Mixed": (5, 0), "Outside": (0,)}


class TestAlbums:
    @pytest.mark.parametrize(
        "sort_by", ["title_asc", "track_count_desc", "play_count_desc"]
    )
    async def test_an_album_is_listed_for_its_library_tracks(self, shelf, sort_by):
        uow, _, albums = shelf
        page = await uow.get_album_repository().list_albums(
            user_id=TEST_USER_ID, sort_by=sort_by
        )

        assert [album.title for album in page["albums"]] == ["Mixed"]
        assert page["total"] == 1
        assert page["track_counts"] == {albums["Mixed"].id: 1}

    async def test_an_albums_tracks_can_be_read_in_and_out_of_the_library(self, shelf):
        uow, _, albums = shelf

        async def titles(album: str, **scope: str) -> list[str]:
            entries = await uow.get_album_repository().get_album_tracks(
                albums[album].id, user_id=TEST_USER_ID, **scope
            )
            return [entry.track.title for entry in entries]

        assert await titles("Mixed") == ["Mixed 5"]
        assert await titles("Mixed", library="out") == ["Mixed 0"]
        assert await titles("Outside") == []
        assert await titles("Outside", library="out") == ["Outside 0"]

    async def test_the_count_that_guards_a_discard_sees_every_track(self, shelf):
        uow, _, albums = shelf

        counts = await uow.get_album_repository().count_tracks_by_album(
            [album.id for album in albums.values()], user_id=TEST_USER_ID
        )

        assert counts == {albums["Mixed"].id: 2, albums["Outside"].id: 1}

    async def test_only_library_albums_are_due_for_enrichment(self, shelf, db_session):
        uow, _, albums = shelf
        repo = uow.get_album_repository()

        titles = {album.id: title for title, album in albums.items()}

        async def due() -> list[str]:
            return [titles[i] for i in await repo.list_due_ids(user_id=TEST_USER_ID)]

        assert await due() == ["Mixed"]

        (entry,) = await repo.get_album_tracks(
            albums["Outside"].id, user_id=TEST_USER_ID, library="out"
        )
        await _tag(db_session, entry.track.id, TEST_USER_ID)

        assert sorted(await due()) == ["Mixed", "Outside"]


class TestArtists:
    @_EVERY_KIND
    async def test_a_profile_counts_the_songs_with_any_evidence(
        self, db_session, evidence: Evidence
    ):
        """A batch looks up the evidence of each song, and a listing reads it all."""
        uow = get_unit_of_work(db_session)
        repo = uow.get_artist_repository()
        (artist,) = await repo.save_artists([
            Artist(name="Portishead", user_id=TEST_USER_ID)
        ])
        songs = [
            await _credited_track(uow, db_session, title, artist, plays=0)
            for title in ("Roads", "Outside")
        ]

        async def counted() -> tuple[int, str | None]:
            profiles = await repo.get_profiles([artist.id], user_id=TEST_USER_ID)
            return profiles[artist.id].track_count, profiles[artist.id].example_title

        assert await counted() == (0, None)

        await evidence(db_session, songs[0], TEST_USER_ID)

        assert await counted() == (1, "Roads")

    @pytest.mark.parametrize("sort_by", ["name_asc", "play_count_desc"])
    async def test_an_artist_is_listed_for_a_library_track_or_as_a_favorite(
        self, shelf, sort_by
    ):
        uow, artists, _ = shelf
        mixed, outside = artists["Mixed"], artists["Outside"]
        repo = uow.get_artist_repository()

        before = await repo.list_artists(user_id=TEST_USER_ID, sort_by=sort_by)
        await uow.get_artist_favorite_repository().favorite(
            outside.id, user_id=TEST_USER_ID
        )
        after = await repo.list_artists(user_id=TEST_USER_ID, sort_by=sort_by)

        assert [artist.name for artist in before["artists"]] == ["Mixed"]
        assert before["total"] == 1
        assert [artist.name for artist in after["artists"]] == ["Mixed", "Outside"]
        assert after["total"] == 2
        assert after["track_counts"] == {mixed.id: 1, outside.id: 0}
        assert after["play_counts"] == {mixed.id: 5, outside.id: 0}

    async def test_only_library_artists_are_due_for_enrichment(self, shelf):
        uow, artists, _ = shelf
        repo = uow.get_artist_repository()

        names = {artist.id: name for name, artist in artists.items()}

        async def due() -> list[str]:
            return [names[i] for i in await repo.list_due_ids(user_id=TEST_USER_ID)]

        assert await due() == ["Mixed"]

        await uow.get_artist_favorite_repository().favorite(
            artists["Outside"].id, user_id=TEST_USER_ID
        )

        assert sorted(await due()) == ["Mixed", "Outside"]


class TestDashboard:
    async def test_the_track_totals_count_the_library(self, db_session):
        for title, plays in (("Played", 1), ("Outside", 0)):
            track = await seed_db_track(db_session, title=title, play_count=plays)
            await _map(db_session, track.id, "tidal")

        stats = (
            await get_unit_of_work(db_session)
            .get_stats_repository()
            .get_dashboard_aggregates(user_id=TEST_USER_ID)
        )

        assert stats["total_tracks"] == 1
        assert stats["tracks_by_connector"] == {"tidal": 1}
