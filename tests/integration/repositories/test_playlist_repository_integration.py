"""Integration tests for PlaylistRepository with real database operations following modern patterns."""

from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid7

import pytest

from src.domain.entities import ArtistCredit, Playlist, Track
from src.domain.entities.artist import Artist
from src.domain.exceptions import NotFoundError
from src.infrastructure.persistence.database.models import DBPlaylist
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID, make_playlist, make_track
from tests.fixtures.tenants import PREDICATE


class TestPlaylistRepositoryIntegration:
    """Integration tests for playlist repository with real database operations."""

    async def test_save_and_retrieve_playlist(self, db_session):
        """Test saving and retrieving a playlist with automatic cleanup tracking."""
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()
        track_repo = uow.get_track_repository()

        track1 = make_track(
            title=f"TEST_Track_{uuid4()}",
            artist=f"TEST_Artist_{uuid4()}",
            connector_track_identifiers={},
        )
        track2 = make_track(
            title=f"TEST_Track_{uuid4()}",
            artist=f"TEST_Artist_{uuid4()}",
            connector_track_identifiers={},
        )

        saved_track1 = await track_repo.save_track(track1)
        saved_track2 = await track_repo.save_track(track2)

        test_playlist = Playlist.from_tracklist(
            name=f"TEST_Playlist_{uuid4()}",
            tracklist=[saved_track1, saved_track2],
            description="Test playlist for integration testing",
            user_id=TEST_USER_ID,
        )
        spotify_id = f"spotify_{uuid4()}"
        test_playlist = Playlist(
            id=test_playlist.id,
            name=test_playlist.name,
            description=test_playlist.description,
            entries=test_playlist.entries,
            connector_playlist_identifiers={"spotify": spotify_id},
            user_id=TEST_USER_ID,
        )

        saved_playlist = await playlist_repo.save_playlist(test_playlist)

        assert saved_playlist.id is not None
        assert saved_playlist.name == test_playlist.name
        assert len(saved_playlist.tracks) == 2

        retrieved_playlist = await playlist_repo.get_by_id(saved_playlist.id)
        assert retrieved_playlist is not None
        assert retrieved_playlist.name == test_playlist.name
        assert len(retrieved_playlist.tracks) == 2

    async def test_delete_playlist_hard_delete(self, db_session):
        """Test that playlist deletion is a hard delete with cascading cleanup."""
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        test_playlist = Playlist.from_tracklist(
            name=f"TEST_Playlist_Delete_{uuid4()}",
            tracklist=[],
            user_id=TEST_USER_ID,
        )
        test_playlist = Playlist(
            id=test_playlist.id,
            name=test_playlist.name,
            entries=test_playlist.entries,
            connector_playlist_identifiers={},
            user_id=TEST_USER_ID,
        )

        saved_playlist = await playlist_repo.save_playlist(test_playlist)

        retrieved = await playlist_repo.get_by_id(saved_playlist.id)
        assert retrieved is not None

        delete_result = await playlist_repo.delete_playlist(
            saved_playlist.id, user_id=TEST_USER_ID
        )
        assert delete_result is True

        with pytest.raises(
            NotFoundError, match=f"Entity with ID {saved_playlist.id} not found"
        ):
            await playlist_repo.get_by_id(saved_playlist.id)

    async def test_playlist_with_connector_identifiers(self, db_session):
        """Test playlist with connector identifiers using correct field names."""
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        test_playlist = Playlist.from_tracklist(
            name=f"TEST_Playlist_Connectors_{uuid4()}",
            tracklist=[],
            user_id=TEST_USER_ID,
        )
        test_playlist = Playlist(
            id=test_playlist.id,
            name=test_playlist.name,
            entries=test_playlist.entries,
            connector_playlist_identifiers={
                "spotify": f"spotify_{uuid4()}",
                "lastfm": f"lastfm_{uuid4()}",
            },
            user_id=TEST_USER_ID,
        )

        saved_playlist = await playlist_repo.save_playlist(test_playlist)

        assert (
            saved_playlist.connector_playlist_identifiers
            == test_playlist.connector_playlist_identifiers
        )
        assert "spotify" in saved_playlist.connector_playlist_identifiers
        assert "lastfm" in saved_playlist.connector_playlist_identifiers

        retrieved_playlist = await playlist_repo.get_by_id(saved_playlist.id)
        assert (
            retrieved_playlist.connector_playlist_identifiers
            == test_playlist.connector_playlist_identifiers
        )

    async def test_round_trip_preserves_tracks_and_connector_ids(self, db_session):
        """A non-empty playlist round-trips BOTH its tracks and its
        connector_playlist_identifiers through the production get path.

        Closes the gap the eager-load refactor hinges on: ``to_domain`` reads
        ``tracks -> track`` and ``mappings -> connector_playlist`` via no-I/O
        primitives, so the deep ``get_default_relationships`` chain MUST
        materialize both. Existing tests covered tracks-without-connector-ids
        (``test_save_and_retrieve_playlist``) and connector-ids-without-tracks
        (``test_playlist_with_connector_identifiers``) separately — only their
        combination exercises the silent-empty failure mode.
        """
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()
        track_repo = uow.get_track_repository()

        saved_track1 = await track_repo.save_track(
            make_track(
                title=f"TEST_Track_{uuid4()}",
                artist=f"TEST_Artist_{uuid4()}",
                connector_track_identifiers={},
            )
        )
        saved_track2 = await track_repo.save_track(
            make_track(
                title=f"TEST_Track_{uuid4()}",
                artist=f"TEST_Artist_{uuid4()}",
                connector_track_identifiers={},
            )
        )

        base = Playlist.from_tracklist(
            name=f"TEST_Playlist_{uuid4()}",
            tracklist=[saved_track1, saved_track2],
            user_id=TEST_USER_ID,
        )
        connector_ids = {
            "spotify": f"spotify_{uuid4()}",
            "lastfm": f"lastfm_{uuid4()}",
        }
        playlist = Playlist(
            id=base.id,
            name=base.name,
            entries=base.entries,
            connector_playlist_identifiers=connector_ids,
            user_id=TEST_USER_ID,
        )
        saved = await playlist_repo.save_playlist(playlist)

        # Production read path (explicit loader).
        retrieved = await playlist_repo.get_playlist_by_id(
            saved.id, user_id=TEST_USER_ID
        )
        assert len(retrieved.entries) == 2
        assert {e.track.title for e in retrieved.entries} == {
            saved_track1.title,
            saved_track2.title,
        }
        assert retrieved.connector_playlist_identifiers == connector_ids

        # Inherited get_by_id path must agree (both share the deep loader).
        via_get_by_id = await playlist_repo.get_by_id(saved.id)
        assert len(via_get_by_id.entries) == 2
        assert via_get_by_id.connector_playlist_identifiers == connector_ids

    async def test_update_adds_removes_and_reorders_tracks(self, db_session):
        """Re-saving a playlist makes its stored tracklist match the new one.

        [t0, t1, t2] becomes [t2, t3, t1]: t0 is removed, t2 moves from last
        to first, t1 moves from position 1 to last, and t3 is added between.
        """
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()
        track_repo = uow.get_track_repository()

        tracks = []
        for i in range(4):
            track = make_track(
                title=f"TEST_Track_{i}_{uuid4()}",
                artist=f"TEST_Artist_{i}_{uuid4()}",
                connector_track_identifiers={},
            )
            saved_track = await track_repo.save_track(track)
            tracks.append(saved_track)

        initial_playlist = Playlist.from_tracklist(
            name=f"TEST_Playlist_Management_{uuid4()}",
            tracklist=tracks[:3],
            user_id=TEST_USER_ID,
        )
        saved_playlist = await playlist_repo.save_playlist(initial_playlist)
        assert [t.id for t in saved_playlist.tracks] == [t.id for t in tracks[:3]]

        target = [tracks[2], tracks[3], tracks[1]]
        temp = Playlist.from_tracklist(
            name=saved_playlist.name, tracklist=target, user_id=TEST_USER_ID
        )
        updated_playlist = Playlist(
            id=saved_playlist.id,
            name=temp.name,
            entries=temp.entries,
            connector_playlist_identifiers=saved_playlist.connector_playlist_identifiers,
            user_id=TEST_USER_ID,
        )

        await playlist_repo.save_playlist(updated_playlist)

        retrieved_playlist = await playlist_repo.get_by_id(saved_playlist.id)
        assert [t.id for t in retrieved_playlist.tracks] == [t.id for t in target]

    async def test_playlist_error_handling_scenarios(self, db_session):
        """Test playlist repository error handling and edge cases."""
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        nonexistent_id = uuid4()
        with pytest.raises(
            NotFoundError, match=f"Entity with ID {nonexistent_id} not found"
        ):
            await playlist_repo.get_by_id(nonexistent_id)

        delete_result = await playlist_repo.delete_playlist(
            uuid4(), user_id=TEST_USER_ID
        )
        assert delete_result is False

        empty_name_playlist = Playlist.from_tracklist(
            name="",  # Empty name
            tracklist=[],
            user_id=TEST_USER_ID,
        )
        empty_name_playlist = Playlist(
            id=empty_name_playlist.id,
            name=empty_name_playlist.name,
            entries=empty_name_playlist.entries,
            connector_playlist_identifiers={},
            user_id=TEST_USER_ID,
        )

        with pytest.raises(ValueError, match="must have a name"):
            await playlist_repo.save_playlist(empty_name_playlist)

    async def test_playlist_duplicate_track_handling(self, db_session):
        """Test how playlists handle duplicate tracks (same track multiple times)."""
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()
        track_repo = uow.get_track_repository()

        test_track = make_track(
            title=f"TEST_Duplicate_Track_{uuid4()}",
            artist=f"TEST_Artist_{uuid4()}",
            connector_track_identifiers={},
        )

        saved_track = await track_repo.save_track(test_track)

        playlist_with_duplicates = Playlist.from_tracklist(
            name=f"TEST_Playlist_Duplicates_{uuid4()}",
            tracklist=[saved_track, saved_track, saved_track],
            user_id=TEST_USER_ID,  # Same track 3 times
        )
        playlist_with_duplicates = Playlist(
            id=playlist_with_duplicates.id,
            name=playlist_with_duplicates.name,
            entries=playlist_with_duplicates.entries,
            connector_playlist_identifiers={},
            user_id=TEST_USER_ID,
        )

        saved_playlist = await playlist_repo.save_playlist(playlist_with_duplicates)

        retrieved_playlist = await playlist_repo.get_by_id(saved_playlist.id)
        assert len(retrieved_playlist.tracks) == 3

        for track in retrieved_playlist.tracks:
            assert track.id == saved_track.id
            assert track.title == saved_track.title

    async def test_save_playlist_dedupes_on_connector_id_with_fresh_local_uuid(
        self, db_session
    ):
        """Saving a fresh-UUID Playlist with the same (connector, connector_playlist_id)
        as an existing one must take the update path, not collide on uq_connector_playlist.

        Regression for v0.7.8.11: workflow source nodes mint a fresh local UUID
        on every run. Without natural-identity dedup, the second run hits
        UniqueViolation on playlist_mappings.connector_playlist_id.
        """
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        spotify_id = f"spotify_{uuid4()}"
        user_id = TEST_USER_ID
        playlist_name = f"TEST_NaturalIdentity_{uuid4()}"

        first = Playlist.from_tracklist(
            name=playlist_name, tracklist=[], user_id=TEST_USER_ID
        )
        first = Playlist(
            id=first.id,
            name=first.name,
            user_id=user_id,
            entries=first.entries,
            connector_playlist_identifiers={"spotify": spotify_id},
        )
        first_saved = await playlist_repo.save_playlist(first)

        # Second save with a fresh local UUID but identical connector identity —
        # this is exactly what a workflow source-node re-run produces.
        second = Playlist.from_tracklist(
            name=playlist_name, tracklist=[], user_id=TEST_USER_ID
        )
        second = Playlist(
            id=second.id,
            name=f"{playlist_name}_renamed",
            user_id=user_id,
            entries=second.entries,
            connector_playlist_identifiers={"spotify": spotify_id},
        )
        second_saved = await playlist_repo.save_playlist(second)

        # Natural-identity dedup: same local UUID on both saves
        assert second_saved.id == first_saved.id
        # Update path took effect (rename applied)
        assert second_saved.name == f"{playlist_name}_renamed"

    @pytest.mark.owner_role(PREDICATE)
    async def test_save_playlist_isolates_users_with_same_connector_id(
        self, db_session
    ):
        """Two users importing the same external playlist must each own a
        separate canonical row, mapped to the shared connector_playlist.

        Regression for v0.7.8.13: ``uq_connector_playlist`` was global, so
        User B's save would either crash on UniqueViolation or — under the
        v0.7.8.12 probe — route into User A's playlist row and silently
        overwrite it. The user-scoped constraint
        ``uq_user_connector_playlist`` lets both saves coexist.
        """
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        spotify_id = f"spotify_{uuid4()}"
        user_a = f"user-a-{uuid4()}"
        user_b = f"user-b-{uuid4()}"
        name = f"TEST_MultiUser_{uuid4()}"

        playlist_a = Playlist(
            name=f"{name}_A",
            user_id=user_a,
            connector_playlist_identifiers={"spotify": spotify_id},
        )
        saved_a = await playlist_repo.save_playlist(playlist_a)

        playlist_b = Playlist(
            name=f"{name}_B",
            user_id=user_b,
            connector_playlist_identifiers={"spotify": spotify_id},
        )
        saved_b = await playlist_repo.save_playlist(playlist_b)

        # Each user owns a distinct canonical row.
        assert saved_a.id != saved_b.id
        assert saved_a.user_id == user_a
        assert saved_b.user_id == user_b
        # Names preserved — User B's save did not overwrite User A's row.
        assert saved_a.name == f"{name}_A"
        assert saved_b.name == f"{name}_B"
        # Both mappings still point at the same shared external playlist.
        assert saved_a.connector_playlist_identifiers == {"spotify": spotify_id}
        assert saved_b.connector_playlist_identifiers == {"spotify": spotify_id}


class TestListAllPlaylists:
    """Search and sort of the playlist listing."""

    async def _list(self, db_session, *rows: tuple[str, int, int], **kwargs):
        """Store ``(name, track_count, day updated)`` rows, then list the names."""
        db_session.add_all([
            DBPlaylist(
                id=UUID(int=index),
                user_id=TEST_USER_ID,
                name=name,
                track_count=track_count,
                updated_at=datetime(2026, 1, day, tzinfo=UTC),
            )
            for index, (name, track_count, day) in enumerate(rows, start=1)
        ])
        await db_session.flush()
        repo = get_unit_of_work(db_session).get_playlist_repository()
        found = await repo.list_all_playlists(user_id=TEST_USER_ID, **kwargs)
        return [p.name for p in found]

    @pytest.mark.parametrize(
        ("sort", "expected"),
        [
            ({}, ["Cedar", "Ash", "birch"]),
            ({"sort_by": "name_asc"}, ["Ash", "birch", "Cedar"]),
            ({"sort_by": "name_desc"}, ["Cedar", "birch", "Ash"]),
            ({"sort_by": "track_count_asc"}, ["Ash", "Cedar", "birch"]),
            ({"sort_by": "track_count_desc"}, ["birch", "Cedar", "Ash"]),
            ({"sort_by": "updated_at_asc"}, ["birch", "Ash", "Cedar"]),
            ({"sort_by": "updated_at_desc"}, ["Cedar", "Ash", "birch"]),
        ],
        ids=lambda value: (
            value.get("sort_by", "default") if isinstance(value, dict) else ""
        ),
    )
    async def test_sorts(self, db_session, sort, expected):
        rows = [("Ash", 1, 2), ("Cedar", 5, 3), ("birch", 9, 1)]

        assert await self._list(db_session, *rows, **sort) == expected

    async def test_ties_are_ordered_by_id(self, db_session):
        rows = [("C", 4, 1), ("A", 4, 1), ("B", 4, 1)]

        listed = await self._list(db_session, *rows, sort_by="track_count_desc")

        assert listed == ["C", "A", "B"]

    async def test_reads_the_connector_id_but_not_its_track_list(
        self, db_session, captured_sql
    ):
        uow = get_unit_of_work(db_session)
        repo = uow.get_playlist_repository()
        track = await uow.get_track_repository().save_track(make_track())
        await repo.save_playlist(
            make_playlist(
                tracks=[track], connector_playlist_identifiers={"spotify": "sp1"}
            )
        )
        db_session.expunge_all()
        captured_sql.clear()

        [listed] = await repo.list_all_playlists(user_id=TEST_USER_ID)

        assert listed.connector_playlist_identifiers == {"spotify": "sp1"}
        [read] = [s for s in captured_sql if "FROM connector_playlists" in s]
        assert "connector_playlist_identifier" in read
        assert "items" not in read

    async def test_query_wildcards_are_literal(self, db_session):
        rows = [("100% Soul", 0, 1), ("100 Soul", 0, 1)]

        assert await self._list(db_session, *rows, query="0% s") == ["100% Soul"]


class TestIsOwnedBy:
    """is_owned_by is an ownership probe, not a hydration path."""

    async def test_true_for_owner(self, db_session):
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        owner = TEST_USER_ID
        saved = await playlist_repo.save_playlist(
            Playlist(name=f"TEST_Owned_{uuid4()}", user_id=owner)
        )

        assert await playlist_repo.is_owned_by(saved.id, user_id=owner) is True

    @pytest.mark.owner_role(PREDICATE)
    async def test_false_for_other_user(self, db_session):
        """Another user's playlist reads the same as a missing one."""
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        owner = f"owner-{uuid4()}"
        saved = await playlist_repo.save_playlist(
            Playlist(name=f"TEST_Owned_{uuid4()}", user_id=owner)
        )

        assert (
            await playlist_repo.is_owned_by(saved.id, user_id=f"intruder-{uuid4()}")
            is False
        )

    async def test_false_for_unknown_playlist(self, db_session):
        uow = get_unit_of_work(db_session)
        playlist_repo = uow.get_playlist_repository()

        assert await playlist_repo.is_owned_by(uuid7(), user_id=TEST_USER_ID) is False


class TestPlaylistReadCredits:
    """A playlist read carries each credit's canonical ``artist_id``."""

    async def test_get_playlist_by_id_gives_each_credit_its_artist_id(self, db_session):
        """Catches a playlist read that builds credits from the JSONB names.

        Those credits carry ``artist_id=None``, so ``filter.by_artist_ids``
        after a playlist source dropped every track.
        """
        uow = get_unit_of_work(db_session)
        playlist_repo, track_repo, artist_repo = (
            uow.get_playlist_repository(),
            uow.get_track_repository(),
            uow.get_artist_repository(),
        )
        user_id = TEST_USER_ID
        (artist,) = await artist_repo.save_artists([
            Artist(name="Caribou", user_id=user_id)
        ])
        (track,) = await track_repo.save_tracks([
            Track(
                user_id=user_id,
                title="Odessa",
                artists=[
                    ArtistCredit(
                        credited_name="Caribou", artist_id=artist.id, join_phrase=" & "
                    ),
                    ArtistCredit(credited_name="Koushik"),
                ],
            )
        ])
        saved = await playlist_repo.save_playlist(
            Playlist.from_tracklist(
                name=f"TEST_Credits_{uuid4()}", tracklist=[track], user_id=user_id
            )
        )

        read = await playlist_repo.get_playlist_by_id(saved.id, user_id=user_id)

        assert [
            [(c.credited_name, c.artist_id, c.join_phrase) for c in t.artists]
            for t in read.tracks
        ] == [[("Caribou", artist.id, " & "), ("Koushik", None, None)]]
