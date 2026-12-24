"""Integration tests for :class:`ArtistRepository`.

The canonical artist round trip, the listing's every sort (including the three
that order by something ``artists`` does not store), the one credit aggregate
behind the track-count sort, the play totals, its search, favorites filter and keyset paging,
the enrichment queue, and the tenant scoping that *is* the isolation in
production.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

import pytest
from sqlalchemy import update

from src.domain.entities.artist import Artist
from src.domain.entities.track import ArtistCredit, Track
from src.domain.repositories.artist import ArtistIdentity, ArtistListingPage
from src.domain.repositories.track import LibraryTotals
from src.infrastructure.persistence.database.models import DBTrack, DBTrackArtist
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_connector_artist, put_in_library
from tests.fixtures.tenants import PREDICATE, TEST_USER_ID


def _user() -> str:
    return f"artist-user-{uuid7()}"


async def _save_artists(repo, user_id: str, *names: str) -> list[Artist]:
    return await repo.save_artists([
        Artist(name=name, user_id=user_id) for name in names
    ])


async def _favorites(repo, user_id: str, *names: str) -> list[Artist]:
    """Artists that the library holds also without a track of theirs."""
    artists = await _save_artists(repo, user_id, *names)
    for artist in artists:
        await repo.favorites.favorite(artist.id, user_id=user_id)
    return artists


async def _credit_tracks(uow, user_id: str, artist: Artist, count: int) -> None:
    """Persist ``count`` library tracks that credit ``artist`` by the dual write."""
    saved = await uow.get_track_repository().save_tracks([
        Track(
            id=None,
            user_id=user_id,
            title=f"{artist.name} {index}",
            artists=[ArtistCredit(credited_name=artist.name, artist_id=artist.id)],
        )
        for index in range(count)
    ])
    await put_in_library(uow, *(track.id for track in saved), user_id=user_id)


async def _played_track(
    session, plays: int, *credited: Artist, user_id: str = TEST_USER_ID
) -> UUID:
    """Persist one track with ``plays`` plays that credits each artist in order."""
    (track,) = (
        await get_unit_of_work(session)
        .get_track_repository()
        .save_tracks([
            Track(
                id=None,
                user_id=user_id,
                title=f"Track {uuid7()}",
                artists=[
                    ArtistCredit(credited_name=artist.name, artist_id=artist.id)
                    for artist in credited
                ]
                or [ArtistCredit(credited_name="Nobody")],
            )
        ])
    )
    await session.execute(
        update(DBTrack).where(DBTrack.id == track.id).values(play_count=plays)
    )
    return track.id


async def _walk(repo, sort_by: str, *, limit: int) -> list[ArtistListingPage]:
    """Every page of the listing, each one sought from the page before it."""
    pages: list[ArtistListingPage] = []
    after_value, after_id = None, None
    for _ in range(10):
        page = await repo.list_artists(
            user_id=TEST_USER_ID,
            sort_by=sort_by,
            limit=limit,
            after_value=after_value,
            after_id=after_id,
            include_total=after_id is None,
        )
        pages.append(page)
        if page["next_page_key"] is None:
            return pages
        after_value, after_id = page["next_page_key"]
    pytest.fail("the listing never reached its last page")


class TestSaveAndGet:
    async def test_save_returns_rows_in_input_order_with_their_own_ids(
        self, db_session
    ):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        wanted = [
            Artist(name="Caribou", user_id=user_id, mbid="mb-1", kind="person"),
            Artist(name="Jungle", user_id=user_id),
        ]

        before = datetime.now(UTC)
        saved = await repo.save_artists(wanted)
        after = datetime.now(UTC)

        assert [a.name for a in saved] == ["Caribou", "Jungle"]
        assert [a.id for a in saved] == [a.id for a in wanted]
        assert saved[0].mbid == "mb-1"
        assert saved[0].kind == "person"
        assert saved[0].created_at is not None
        assert before <= saved[0].created_at <= after

    @pytest.mark.owner_role(PREDICATE)
    async def test_get_by_id_is_scoped_to_the_owner(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id, other = _user(), _user()
        (artist,) = await _save_artists(repo, user_id, "Four Tet")

        assert (await repo.get_artist_by_id(artist.id, user_id=user_id)) is not None
        assert (await repo.get_artist_by_id(artist.id, user_id=other)) is None

    async def test_empty_batches_do_not_query(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()

        assert await repo.save_artists([]) == []
        assert await repo.get_library_totals([], user_id=_user()) == LibraryTotals(
            {}, {}
        )


class TestListingSorts:
    async def test_name_sorts_both_directions(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        await _favorites(repo, user_id, "Caribou", "Aphex Twin", "Bonobo")

        ascending = await repo.list_artists(user_id=user_id, sort_by="name_asc")
        descending = await repo.list_artists(user_id=user_id, sort_by="name_desc")

        assert [a.name for a in ascending["artists"]] == [
            "Aphex Twin",
            "Bonobo",
            "Caribou",
        ]
        assert [a.name for a in descending["artists"]] == [
            "Caribou",
            "Bonobo",
            "Aphex Twin",
        ]
        assert ascending["total"] == 3

    async def test_track_count_sort_orders_by_a_column_the_table_does_not_have(
        self, db_session
    ):
        uow = get_unit_of_work(db_session)
        repo = uow.get_artist_repository()
        user_id = TEST_USER_ID
        few, many, none = await _favorites(repo, user_id, "Few", "Many", "None")
        await _credit_tracks(uow, user_id, few, 1)
        await _credit_tracks(uow, user_id, many, 3)

        page = await repo.list_artists(user_id=user_id, sort_by="track_count_desc")

        assert [a.name for a in page["artists"]] == ["Many", "Few", "None"]
        assert page["track_counts"] == {many.id: 3, few.id: 1, none.id: 0}

        ascending = await repo.list_artists(user_id=user_id, sort_by="track_count_asc")
        assert [a.name for a in ascending["artists"]] == ["None", "Few", "Many"]

    async def test_favorited_at_sort_puts_unfavorited_artists_last(self, db_session):
        uow = get_unit_of_work(db_session)
        repo, favorites = (
            uow.get_artist_repository(),
            uow.get_artist_favorite_repository(),
        )
        user_id = TEST_USER_ID
        first, second, never = await _save_artists(
            repo, user_id, "First", "Second", "Never"
        )
        await _credit_tracks(uow, user_id, never, 1)
        await favorites.favorite(first.id, user_id=user_id)
        await favorites.favorite(second.id, user_id=user_id)

        page = await repo.list_artists(user_id=user_id, sort_by="favorited_at_desc")

        names = [a.name for a in page["artists"]]
        assert names[-1] == "Never"
        assert set(names[:2]) == {"First", "Second"}
        assert page["favorited_ids"] == {first.id, second.id}


class TestTotals:
    @pytest.mark.parametrize("sort_by", ["track_count_desc", "play_count_desc"])
    async def test_a_page_sorted_by_a_total_sums_the_library_one_time(
        self, db_session, captured_sql, sort_by
    ):
        """The totals that the page shows are summed for its own artists only."""
        repo = get_unit_of_work(db_session).get_artist_repository()
        (artist,) = await _save_artists(repo, TEST_USER_ID, "Played")
        await _played_track(db_session, 3, artist)
        captured_sql.clear()

        await repo.list_artists(
            user_id=TEST_USER_ID, sort_by=sort_by, include_total=False
        )

        sums = [sql for sql in captured_sql if "GROUP BY" in sql]
        assert ["track_artists.artist_id IN (" in sql for sql in sums] == [False, True]

    async def test_an_artist_credited_twice_on_one_track_counts_it_once(
        self, real_unit_of_work, real_artist_repository, real_track_repository
    ):
        user_id = TEST_USER_ID
        two, twice, _zero = await _favorites(
            real_artist_repository, user_id, "Two", "Twice", "Zero"
        )
        await _credit_tracks(real_unit_of_work, user_id, two, 2)
        (remix,) = await real_track_repository.save_tracks([
            Track(
                id=None,
                user_id=user_id,
                title="Twice (Twice Remix)",
                artists=[
                    ArtistCredit(credited_name="Twice", artist_id=twice.id),
                    ArtistCredit(credited_name="Twice", artist_id=twice.id),
                ],
            )
        ])

        await put_in_library(real_unit_of_work, remix.id)

        first = await real_artist_repository.list_artists(
            user_id=user_id, sort_by="track_count_desc", limit=2
        )

        assert [a.name for a in first["artists"]] == ["Two", "Twice"]
        assert first["track_counts"] == {two.id: 2, twice.id: 1}
        assert first["next_page_key"] == (1, twice.id)
        second = await real_artist_repository.list_artists(
            user_id=user_id,
            sort_by="track_count_desc",
            limit=2,
            after_value=1,
            after_id=twice.id,
        )
        assert [a.name for a in second["artists"]] == ["Zero"]


class TestPlays:
    async def test_the_default_order_is_most_plays_first(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        few, most, none = await _favorites(
            repo, TEST_USER_ID, "A Few", "Most", "Never Played"
        )
        await _played_track(db_session, 4, few)
        await _played_track(db_session, 3, most)
        await _played_track(db_session, 2, most)

        page = await repo.list_artists(user_id=TEST_USER_ID)

        assert [a.name for a in page["artists"]] == ["Most", "A Few", "Never Played"]
        assert page["play_counts"] == {most.id: 5, few.id: 4, none.id: 0}

    async def test_a_track_counts_once_for_each_artist_it_credits(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        twice, once, guest = await _save_artists(
            repo, TEST_USER_ID, "Twice", "Once", "Guest"
        )
        await _played_track(db_session, 6, twice, guest, twice)
        await _played_track(db_session, 7, once)

        page = await repo.list_artists(user_id=TEST_USER_ID, sort_by="play_count_desc")
        by_name = await repo.list_artists(user_id=TEST_USER_ID, sort_by="name_asc")

        assert page["artists"][0].id == once.id
        assert page["play_counts"] == {once.id: 7, twice.id: 6, guest.id: 6}
        assert by_name["play_counts"] == page["play_counts"]

    @pytest.mark.parametrize("sort_by", ["play_count_desc", "play_count_asc"])
    async def test_paging_through_a_tie_shows_each_artist_once(
        self, db_session, sort_by
    ):
        repo = get_unit_of_work(db_session).get_artist_repository()
        artists = await _favorites(repo, TEST_USER_ID, "A", "B", "C", "D", "E", "F")
        plays = [9, 3, 3, 3, 0, 0]
        for artist, count in zip(artists, plays, strict=True):
            await _played_track(db_session, count, artist)

        seen = [
            (artist.id, page["play_counts"][artist.id])
            for page in await _walk(repo, sort_by, limit=2)
            for artist in page["artists"]
        ]

        assert len(seen) == 6
        assert {artist_id for artist_id, _ in seen} == {a.id for a in artists}
        assert [count for _, count in seen] == sorted(
            plays, reverse=sort_by == "play_count_desc"
        )

    @pytest.mark.owner_role(PREDICATE)
    async def test_another_users_plays_are_not_counted(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        mine, theirs = _user(), _user()
        (artist,) = await _save_artists(repo, mine, "Shared Name")
        (their_artist,) = await _save_artists(repo, theirs, "Shared Name")
        await _played_track(db_session, 2, artist, user_id=mine)
        their_track = await _played_track(db_session, 50, their_artist, user_id=theirs)
        uncredited = await _played_track(db_session, 80, user_id=mine)
        # Rows that cross tenants: only the user predicates keep them out.
        db_session.add_all([
            DBTrackArtist(
                user_id=owner,
                track_id=track_id,
                artist_id=artist.id,
                position=9,
                credited_name=artist.name,
            )
            for owner, track_id in ((mine, their_track), (theirs, uncredited))
        ])
        await db_session.flush()

        page = await repo.list_artists(user_id=mine)
        by_name = await repo.list_artists(user_id=mine, sort_by="name_asc")

        assert page["play_counts"] == by_name["play_counts"] == {artist.id: 2}
        totals = await repo.get_library_totals([their_artist.id], user_id=mine)
        assert totals.play_counts == {their_artist.id: 0}


class TestListingFilters:
    async def test_query_matches_a_substring_case_insensitively(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        await _favorites(repo, user_id, "Totally Enormous Extinct Dinosaurs", "TEED")

        page = await repo.list_artists(user_id=user_id, query="enormous")

        assert [a.name for a in page["artists"]] == [
            "Totally Enormous Extinct Dinosaurs"
        ]
        assert page["total"] == 1

    async def test_favorites_only_keeps_the_favorited_rows(self, db_session):
        uow = get_unit_of_work(db_session)
        repo, favorites = (
            uow.get_artist_repository(),
            uow.get_artist_favorite_repository(),
        )
        user_id = TEST_USER_ID
        kept, dropped = await _save_artists(repo, user_id, "Kept", "Dropped")
        await favorites.favorite(kept.id, user_id=user_id)

        page = await repo.list_artists(user_id=user_id, favorites_only=True)

        assert [a.id for a in page["artists"]] == [kept.id]
        assert dropped.id not in page["favorited_ids"]

    async def test_connector_names_come_back_per_artist(self, db_session):
        uow = get_unit_of_work(db_session)
        repo, connectors = (
            uow.get_artist_repository(),
            uow.get_artist_connector_repository(),
        )
        user_id = TEST_USER_ID
        (artist,) = await _favorites(repo, user_id, "Mapped")
        stored = await connectors.upsert_records(
            "spotify",
            [make_connector_artist("sp-1", name="Mapped")],
        )
        await connectors.claim_mappings([
            {
                "user_id": user_id,
                "artist_id": artist.id,
                "connector_artist_id": stored["sp-1"].id,
                "connector_name": "spotify",
                "match_method": "direct",
                "confidence": 90,
            }
        ])

        page = await repo.list_artists(user_id=user_id)

        assert page["connector_names"] == {artist.id: ["spotify"]}


class TestListingPaging:
    async def test_keyset_paging_walks_the_whole_list_once(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        await _favorites(repo, user_id, "A", "B", "C", "D", "E")

        pages = await _walk(repo, "name_asc", limit=2)

        assert [[a.name for a in page["artists"]] for page in pages] == [
            ["A", "B"],
            ["C", "D"],
            ["E"],
        ]

    async def test_an_exactly_full_last_page_emits_no_next_key(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        await _favorites(repo, user_id, "A", "B", "C", "D")

        first = await repo.list_artists(user_id=user_id, sort_by="name_asc", limit=2)
        assert first["next_page_key"] is not None
        second = await repo.list_artists(
            user_id=user_id,
            sort_by="name_asc",
            limit=2,
            after_value=first["next_page_key"][0],
            after_id=first["next_page_key"][1],
        )

        assert [a.name for a in second["artists"]] == ["C", "D"]
        assert second["next_page_key"] is None

    async def test_track_count_cursor_carries_the_computed_value(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_artist_repository()
        user_id = TEST_USER_ID
        many, few = await _save_artists(repo, user_id, "Many", "Few")
        await _credit_tracks(uow, user_id, many, 2)
        await _credit_tracks(uow, user_id, few, 1)

        first = await repo.list_artists(
            user_id=user_id, sort_by="track_count_desc", limit=1
        )

        assert first["next_page_key"] == (2, many.id)
        second = await repo.list_artists(
            user_id=user_id,
            sort_by="track_count_desc",
            limit=1,
            after_value=first["next_page_key"][0],
            after_id=first["next_page_key"][1],
        )
        assert [a.name for a in second["artists"]] == ["Few"]

    async def test_include_total_false_skips_the_count(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        await _favorites(repo, user_id, "A")

        page = await repo.list_artists(user_id=user_id, include_total=False)

        assert page["total"] is None
        assert len(page["artists"]) == 1


async def _identities(repo, user_id: str, *artists) -> list[tuple]:
    """The stored (MBID, kind) of each artist."""
    stored = [await repo.get_artist_by_id(a.id, user_id=user_id) for a in artists]
    return [(artist.mbid, artist.kind) for artist in stored]


class TestEnrichmentQueue:
    async def test_artists_without_an_mbid_are_queued_oldest_first(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        anchored, older = await _favorites(repo, user_id, "Anchored", "Older")
        (newer,) = await _favorites(repo, user_id, "Newer")
        await repo.set_identity(
            [ArtistIdentity(anchored.id, "mb-anchor", "group")], user_id=user_id
        )

        queued = await repo.list_needing_enrichment(user_id=user_id)

        assert [a.id for a in queued] == [older.id, newer.id]

    async def test_older_than_widens_the_queue_to_stale_anchors(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        (anchored,) = await _favorites(repo, user_id, "Anchored")
        await repo.set_identity(
            [ArtistIdentity(anchored.id, "mb", None)], user_id=user_id
        )

        assert await repo.list_needing_enrichment(user_id=user_id) == []
        widened = await repo.list_needing_enrichment(
            user_id=user_id, older_than=datetime.now(UTC) + timedelta(minutes=1)
        )

        assert [a.id for a in widened] == [anchored.id]

    async def test_a_run_can_leave_out_what_it_has_seen(self, db_session):
        """An artist with no MBID stays due, however often a run touches it."""
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        seen, waiting = await _favorites(repo, user_id, "Seen", "Waiting")
        await repo.touch([seen.id], user_id=user_id)

        due = await repo.list_needing_enrichment(user_id=user_id, excluding={seen.id})

        assert [a.id for a in due] == [waiting.id]
        assert await repo.count_needing_enrichment(user_id=user_id) == 2

    async def test_touch_sends_an_artist_to_the_back_of_the_queue(self, db_session):
        """Touch is the "seen, nothing found" mark: the next run tries others first."""
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        (seen,) = await _favorites(repo, user_id, "Seen")
        (waiting,) = await _favorites(repo, user_id, "Waiting")

        await repo.touch([seen.id], user_id=user_id)

        queued = await repo.list_needing_enrichment(user_id=user_id)
        assert [a.id for a in queued] == [waiting.id, seen.id]


class TestSetIdentity:
    async def test_each_artist_takes_its_own_identity(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        band, solo, unnamed = await _save_artists(
            repo, user_id, "Band", "Solo", "Unnamed"
        )

        await repo.set_identity(
            [
                ArtistIdentity(band.id, "mb-band", "group"),
                ArtistIdentity(solo.id, "mb-solo", "person"),
            ],
            user_id=user_id,
        )

        assert await _identities(repo, user_id, band, solo, unnamed) == [
            ("mb-band", "group"),
            ("mb-solo", "person"),
            (None, None),
        ]

    async def test_a_statement_without_a_kind_clears_the_stored_kind(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        user_id = TEST_USER_ID
        (artist,) = await _save_artists(repo, user_id, "Reclassified")
        await repo.set_identity(
            [ArtistIdentity(artist.id, "mb", "group")], user_id=user_id
        )

        await repo.set_identity(
            [ArtistIdentity(artist.id, "mb", None)], user_id=user_id
        )

        assert await _identities(repo, user_id, artist) == [("mb", None)]

    @pytest.mark.owner_role(PREDICATE)
    async def test_another_tenants_artist_is_not_written(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        owner = _user()
        (artist,) = await _save_artists(repo, owner, "Theirs")

        await repo.set_identity(
            [ArtistIdentity(artist.id, "mb-intruder", "person")], user_id=_user()
        )

        assert await _identities(repo, owner, artist) == [(None, None)]


class TestCredits:
    async def test_counts_read_the_credit_rows(self, db_session):
        uow = get_unit_of_work(db_session)
        repo = uow.get_artist_repository()
        user_id = TEST_USER_ID
        (artist,) = await _save_artists(repo, user_id, "Counted")
        await _credit_tracks(uow, user_id, artist, 2)

        totals = await repo.get_library_totals([artist.id], user_id=user_id)

        assert totals.track_counts == {artist.id: 2}


class TestTenantIsolation:
    @pytest.mark.owner_role(PREDICATE)
    async def test_another_tenants_artists_are_never_listed_or_counted(
        self, db_session
    ):
        uow = get_unit_of_work(db_session)
        repo = uow.get_artist_repository()
        mine, theirs = _user(), _user()
        (my_artist,) = await _favorites(repo, mine, "Shared Name")
        (their_artist,) = await _favorites(repo, theirs, "Shared Name")
        await _credit_tracks(uow, theirs, their_artist, 2)

        page = await repo.list_artists(user_id=mine)

        assert [a.id for a in page["artists"]] == [my_artist.id]
        totals = await repo.get_library_totals([their_artist.id], user_id=mine)
        assert totals.track_counts == {their_artist.id: 0}

    @pytest.mark.owner_role(PREDICATE)
    async def test_another_tenant_cannot_touch_or_discard_an_artist(self, db_session):
        repo = get_unit_of_work(db_session).get_artist_repository()
        owner, stranger = _user(), _user()
        (older,) = await _favorites(repo, owner, "Older")
        (newer,) = await _favorites(repo, owner, "Newer")

        await repo.touch([older.id], user_id=stranger)
        await repo.discard([older.id], user_id=stranger)

        queued = await repo.list_needing_enrichment(user_id=owner)
        assert [a.id for a in queued] == [older.id, newer.id]
