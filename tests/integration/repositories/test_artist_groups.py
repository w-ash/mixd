"""Artists that are shown as one: each read that a user sees counts them as one.

The library has Justice, the act with most songs and so the lead, a stray record
of the same act with other songs, and Jungle, which is alone. ``joined`` shows the
stray as Justice. The rest checks what decides a group: the answers, the pages, a
song that credits two, and that the reads which import and look up still see each
artist by itself.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

from attrs import define
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.use_cases._shared.artist_groups import regroup
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.entities.track import ArtistCredit, Track
from src.domain.matching.artist_groups import ArtistAnswer, JoinableArtist, pair_of
from src.domain.repositories.artist import ArtistIdentity
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumArtist,
    DBArtist,
    DBArtistFavorite,
    DBTrack,
    DBTrackArtist,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import put_in_library
from tests.fixtures.contention import racing_sessions, wait_until_blocked
from tests.fixtures.tenants import PREDICATE, TEST_USER_ID

_SAID = datetime(2026, 12, 1, tzinfo=UTC)


class Library:
    """One user's artists and songs, through the repositories."""

    def __init__(self, session: AsyncSession, user_id: str = TEST_USER_ID) -> None:
        self.session, self.user_id = session, user_id
        self.uow = get_unit_of_work(session)
        self.artists = self.uow.get_artist_repository()
        self.groups = self.uow.get_artist_group_repository()
        self.favorites = self.uow.get_artist_favorite_repository()

    async def artist(self, name: str) -> Artist:
        (saved,) = await self.artists.save_artists([
            Artist(name=name, user_id=self.user_id)
        ])
        return saved

    async def song(self, title: str, plays: int, *credited: Artist) -> UUID:
        """A library song that credits each artist in order."""
        (track,) = await self.uow.get_track_repository().save_tracks([
            Track(
                id=None,
                user_id=self.user_id,
                title=title,
                artists=[
                    ArtistCredit(credited_name=artist.name, artist_id=artist.id)
                    for artist in credited
                ],
            )
        ])
        await put_in_library(self.uow, track.id, user_id=self.user_id)
        await self.session.execute(
            update(DBTrack).where(DBTrack.id == track.id).values(play_count=plays)
        )
        return track.id

    async def join(self, member: Artist, lead: Artist) -> None:
        await self.groups.set_leads({member.id: lead.id}, user_id=self.user_id)

    async def on_service(self, artist: Artist, service: str, identifier: str) -> None:
        records = self.uow.get_artist_connector_repository()
        stored = await records.upsert_records(
            service, [ConnectorArtist(service, identifier, artist.name)]
        )
        await records.claim_mappings([
            {
                "user_id": self.user_id,
                "artist_id": artist.id,
                "connector_artist_id": stored[identifier].id,
                "connector_name": service,
                "match_method": "direct",
                "confidence": 100,
            }
        ])


@pytest.fixture
def library(db_session) -> Library:
    return Library(db_session)


@define
class Joined:
    """The library with the stray shown as Justice."""

    library: Library
    justice: Artist
    stray: Artist
    jungle: Artist
    songs: dict[str, UUID]


@pytest.fixture
async def joined(library: Library) -> Joined:
    justice, stray, jungle = [
        await library.artist(name) for name in ("Justice", "JUSTICE (FR)", "Jungle")
    ]
    songs = {
        "Genesis": await library.song("Genesis", 10, justice),
        "D.A.N.C.E.": await library.song("D.A.N.C.E.", 30, justice, jungle),
        "Neverender": await library.song("Neverender", 3, stray),
        # The remix credits both records of the one act.
        "Stress": await library.song("Stress", 5, stray, justice),
    }
    await library.join(stray, justice)
    return Joined(library, justice, stray, jungle, songs)


class TestTheListCountsAGroupAsOne:
    @pytest.mark.parametrize(
        ("sort_by", "names"),
        [
            ("play_count_desc", ["Justice", "Jungle"]),
            ("track_count_desc", ["Justice", "Jungle"]),
            ("name_asc", ["Jungle", "Justice"]),
        ],
    )
    async def test_a_member_has_no_row_and_its_songs_count_for_the_lead(
        self, joined: Joined, sort_by, names
    ):
        page = await joined.library.artists.list_artists(
            user_id=TEST_USER_ID, sort_by=sort_by
        )

        assert [artist.name for artist in page["artists"]] == names
        assert page["total"] == 2
        # "Stress" credits both, and counts one time.
        justice = joined.justice.id
        assert page["track_counts"][justice] == 4
        assert page["play_counts"][justice] == 48

    async def test_the_members_name_finds_the_lead(self, joined: Joined):
        page = await joined.library.artists.list_artists(
            user_id=TEST_USER_ID, query="(fr)"
        )

        assert [artist.id for artist in page["artists"]] == [joined.justice.id]

    async def test_the_lead_is_on_the_services_of_its_members(self, joined: Joined):
        await joined.library.on_service(joined.justice, "spotify", "sp-1")
        await joined.library.on_service(joined.stray, "spotify", "sp-2")
        await joined.library.on_service(joined.stray, "discogs", "d-1")

        page = await joined.library.artists.list_artists(user_id=TEST_USER_ID)

        assert page["connector_names"] == {joined.justice.id: ["discogs", "spotify"]}

    async def test_a_lead_without_a_song_is_listed_for_its_members_song(
        self, library: Library
    ):
        """The list by name asks for each artist, the one by plays sums them."""
        lead, member = await library.artist("Lead"), await library.artist("Member")
        _ = await library.song("Only", 1, member)
        await library.join(member, lead)

        for sort_by in ("name_asc", "play_count_desc"):
            page = await library.artists.list_artists(
                user_id=TEST_USER_ID, sort_by=sort_by
            )
            assert [artist.id for artist in page["artists"]] == [lead.id]
            assert page["track_counts"] == {lead.id: 1}

    async def test_only_the_artists_that_are_asked_for(self, joined: Joined):
        artists = joined.library.artists

        some = await artists.list_artists(
            user_id=TEST_USER_ID, among={joined.jungle.id}
        )
        none = await artists.list_artists(user_id=TEST_USER_ID, among=set())

        assert [artist.id for artist in some["artists"]] == [joined.jungle.id]
        assert (none["artists"], none["total"]) == ([], 0)


class TestTheArtistPageShowsTheGroup:
    async def test_the_address_of_a_member_gives_the_lead(self, joined: Joined):
        artists = joined.library.artists

        for asked in (joined.justice, joined.stray):
            shown = await artists.get_artist_by_id(asked.id, user_id=TEST_USER_ID)
            assert shown is not None
            assert shown.id == joined.justice.id

    async def test_a_lead_has_the_songs_of_all_and_a_member_its_own(
        self, joined: Joined
    ):
        profiles = await joined.library.artists.get_profiles(
            [joined.justice.id, joined.stray.id, joined.jungle.id],
            user_id=TEST_USER_ID,
        )

        assert {
            p.artist.name: (p.track_count, p.play_count, p.example_title)
            for p in profiles.values()
        } == {
            "Justice": (4, 48, "D.A.N.C.E."),
            "JUSTICE (FR)": (2, 8, "Stress"),
            "Jungle": (1, 30, "D.A.N.C.E."),
        }

    async def test_a_song_that_credits_both_namesakes_tells_neither_apart(
        self, library: Library
    ):
        one, other = await library.artist("Halo"), await library.artist("HALO")
        _ = await library.song("Duet", 9, one, other)
        _ = await library.song("Ashes", 2, one)

        profiles = await library.artists.get_profiles(
            [one.id, other.id], user_id=TEST_USER_ID
        )

        # The other one has nothing else.
        assert [profiles[a.id].example_title for a in (one, other)] == ["Ashes", "Duet"]

    async def test_the_description_is_of_the_artist_that_the_page_leads_to(
        self, joined: Joined
    ):
        """``mbid`` can be the famous one of that name, found by the name alone."""
        library, stray = joined.library, joined.stray
        await library.uow.get_artist_connector_repository().upsert_records(
            "musicbrainz",
            [
                ConnectorArtist(
                    "musicbrainz", mbid, "Justice", {"disambiguation": said}
                )
                for mbid, said in (("mb-duo", "French duo"), ("mb-folk", "UK folk"))
            ],
        )
        await library.artists.set_identity(
            [
                ArtistIdentity(stray.id, "mb-duo", "group"),
                ArtistIdentity(joined.jungle.id, "mb-duo", "group"),
            ],
            user_id=TEST_USER_ID,
        )
        await library.artists.set_page_mbids(
            {stray.id: "mb-folk", joined.jungle.id: None}, user_id=TEST_USER_ID
        )

        profiles = await library.artists.get_profiles(
            [stray.id, joined.jungle.id], user_id=TEST_USER_ID
        )

        assert profiles[stray.id].disambiguation == "UK folk"
        assert profiles[joined.jungle.id].disambiguation is None

    @pytest.mark.parametrize("asked", ["justice", "stray"])
    async def test_its_songs_are_those_of_the_group(self, joined: Joined, asked):
        page = await joined.library.uow.get_track_repository().list_tracks(
            user_id=TEST_USER_ID, artist_id=getattr(joined, asked).id
        )

        assert {track.title for track in page["tracks"]} == set(joined.songs)

    @pytest.mark.parametrize("asked", ["justice", "stray"])
    async def test_its_albums_are_those_of_the_group(
        self, joined: Joined, db_session, asked
    ):
        """One album credits the stray. The other names it, and a song links it."""
        credited, evidenced, other = (
            DBAlbum(user_id=TEST_USER_ID, title=title, is_various=False)
            for title in ("Hyperdrama", "Cross", "Volcano")
        )
        db_session.add_all([credited, evidenced, other])
        await db_session.flush()
        songs = joined.songs
        for album, song in (
            (credited, "Genesis"),
            (evidenced, "Neverender"),
            (other, "D.A.N.C.E."),
        ):
            await db_session.execute(
                update(DBTrack)
                .where(DBTrack.id == songs[song])
                .values(album_id=album.id)
            )
        db_session.add_all([
            DBAlbumArtist(
                user_id=TEST_USER_ID,
                album_id=album.id,
                artist_id=artist_id,
                position=0,
                credited_name=name,
            )
            for album, artist_id, name in (
                (credited, joined.stray.id, "Justice"),
                (evidenced, None, "JUSTICE (FR)"),
                (other, joined.jungle.id, "Jungle"),
            )
        ])
        await db_session.flush()

        page = await joined.library.uow.get_album_repository().list_albums(
            user_id=TEST_USER_ID, artist_id=getattr(joined, asked).id
        )

        assert {album.title for album in page["albums"]} == {"Hyperdrama", "Cross"}

    async def test_two_pages_of_one_act_are_one_piece_of_evidence(
        self, joined: Joined, db_session
    ):
        """The album names Justice. One of its songs credits that name to the lead,
        and another one to the stray. No single artist can own the credit."""
        library = joined.library
        album = DBAlbum(user_id=TEST_USER_ID, title="Cross", is_various=False)
        db_session.add(album)
        await db_session.flush()
        await db_session.execute(
            update(DBTrack)
            .where(DBTrack.id.in_([joined.songs[t] for t in ("Genesis", "Neverender")]))
            .values(album_id=album.id)
        )
        await db_session.execute(
            update(DBTrackArtist)
            .where(DBTrackArtist.artist_id == joined.stray.id)
            .values(credited_name="Justice")
        )
        db_session.add(
            DBAlbumArtist(
                user_id=TEST_USER_ID,
                album_id=album.id,
                position=0,
                credited_name="Justice",
            )
        )
        await db_session.flush()
        albums = library.uow.get_album_repository()

        for asked in (joined.justice, joined.stray):
            page = await albums.list_albums(user_id=TEST_USER_ID, artist_id=asked.id)
            (listed,) = page["albums"]
            assert [credit.artist_id for credit in listed.artists] == [
                joined.justice.id
            ]
        assert await albums.link_credit_artists([album.id], user_id=TEST_USER_ID) == 0

        await library.groups.set_leads({joined.stray.id: None}, user_id=TEST_USER_ID)

        page = await albums.list_albums(
            user_id=TEST_USER_ID, artist_id=joined.justice.id
        )
        assert page["albums"] == []


class TestAFavoriteOfAnyIsAFavoriteOfAll:
    @pytest.mark.parametrize("favorited", ["justice", "stray"])
    async def test_every_read_sees_it(self, joined: Joined, favorited):
        library = joined.library
        justice, stray = joined.justice.id, joined.stray.id
        artist = getattr(joined, favorited)
        assert await library.favorites.favorite(artist.id, user_id=TEST_USER_ID)

        page = await library.artists.list_artists(
            user_id=TEST_USER_ID, favorites_only=True
        )
        first = await library.artists.list_artists(
            user_id=TEST_USER_ID, sort_by="favorited_at_desc", limit=1
        )
        stats = await library.uow.get_stats_repository().get_dashboard_aggregates(
            user_id=TEST_USER_ID
        )

        assert [a.id for a in page["artists"]] == [justice]
        assert page["favorited_ids"] == {justice}
        assert [a.id for a in first["artists"]] == [justice]
        assert stats["total_favorite_artists"] == 1
        # For the filter of a workflow, which compares the credits themselves.
        assert await library.favorites.get_favorite_artist_ids(
            user_id=TEST_USER_ID
        ) == {justice, stray}

    @pytest.mark.parametrize(
        ("first", "second"), [("justice", "stray"), ("stray", "justice")]
    )
    async def test_a_second_favorite_in_the_group_is_none(
        self, joined: Joined, first, second
    ):
        favorites = joined.library.favorites
        ids = [getattr(joined, name).id for name in (first, second)]
        _ = await favorites.favorite(ids[0], user_id=TEST_USER_ID)

        assert not await favorites.favorite(ids[1], user_id=TEST_USER_ID)
        assert await favorites.get_favorite_status_batch(
            ids, user_id=TEST_USER_ID
        ) == set(ids)

    async def test_taking_it_off_takes_it_off_all(self, joined: Joined, db_session):
        """Both were favorites before they were joined."""
        library = joined.library
        both = [joined.justice.id, joined.stray.id]
        db_session.add_all([
            DBArtistFavorite(user_id=TEST_USER_ID, artist_id=i, favorited_at=_SAID)
            for i in both
        ])
        await db_session.flush()
        stats = library.uow.get_stats_repository()
        counted = await stats.get_dashboard_aggregates(user_id=TEST_USER_ID)
        assert counted["total_favorite_artists"] == 1

        assert await library.favorites.unfavorite(both[0], user_id=TEST_USER_ID)

        assert not await library.favorites.get_favorite_artist_ids(user_id=TEST_USER_ID)

    async def test_the_group_sorts_by_its_first_favorite(
        self, joined: Joined, db_session
    ):
        """The stray was a favorite before Jungle, and Justice after it."""
        db_session.add_all([
            DBArtistFavorite(
                user_id=TEST_USER_ID,
                artist_id=artist.id,
                favorited_at=_SAID + timedelta(days=day),
            )
            for day, artist in enumerate((joined.stray, joined.jungle, joined.justice))
        ])
        await db_session.flush()

        page = await joined.library.artists.list_artists(
            user_id=TEST_USER_ID, sort_by="favorited_at_desc"
        )

        assert [a.name for a in page["artists"]] == ["Jungle", "Justice"]


class TestNamesakes:
    async def test_names_compare_as_the_matcher_compares_them(self, library: Library):
        beatles, same, symbols, same_symbols, _alone = [
            await library.artist(name)
            for name in ("The Beatles", "BEATLES", "!!!", "!!!", "???")
        ]

        found = await library.artists.find_namesakes(user_id=TEST_USER_ID)

        assert found == {
            beatles.id: {same.id},
            same.id: {beatles.id},
            symbols.id: {same_symbols.id},
            same_symbols.id: {symbols.id},
        }

    async def test_an_artist_without_a_key_is_nobodys_namesake(
        self, library: Library, db_session
    ):
        """The release before the key can store one while a new one is deployed."""
        for _ in range(2):
            await db_session.execute(
                text(
                    "INSERT INTO artists (id, user_id, name, created_at, updated_at) "
                    "VALUES (gen_random_uuid(), :user, 'Mono', now(), now())"
                ),
                {"user": TEST_USER_ID},
            )
        one, other = [await library.artist("Mono") for _ in range(2)]

        found = await library.artists.find_namesakes(user_id=TEST_USER_ID)

        assert found == {one.id: {other.id}, other.id: {one.id}}

    async def test_a_member_is_nobodys_namesake(self, library: Library):
        lead, member, other = [await library.artist("Mono") for _ in range(3)]
        await library.join(member, lead)

        found = await library.artists.find_namesakes([lead.id], user_id=TEST_USER_ID)

        assert found == {lead.id: {other.id}}


class TestLookupsSeeEachArtist:
    async def test_a_member_is_due_by_itself_and_again_also_when_known(
        self, joined: Joined, db_session
    ):
        """The library holds the member through the songs of its group."""
        library = joined.library
        extra = await library.artist("Justice")
        await library.join(extra, joined.justice)
        known = [joined.justice, joined.jungle, joined.stray]
        await library.artists.set_identity(
            [ArtistIdentity(artist.id, "mb", None) for artist in known],
            user_id=TEST_USER_ID,
        )
        _ = await db_session.execute(
            update(DBArtist)
            .where(DBArtist.id != extra.id)
            .values(enriched_at=datetime.now(UTC) - timedelta(days=91))
        )

        due = await library.artists.list_due_ids(user_id=TEST_USER_ID)

        assert due == [extra.id, joined.stray.id]

    async def test_a_credit_and_a_mapping_stay_with_the_member(self, joined: Joined):
        library, stray = joined.library, joined.stray
        await library.on_service(stray, "spotify", "sp-2")

        owners = await library.uow.get_artist_connector_repository().get_full_mappings(
            [joined.justice.id, stray.id], user_id=TEST_USER_ID
        )
        songs = await library.uow.get_track_repository().find_tracks_by_ids(
            [joined.songs["Neverender"]], with_credits=True
        )

        assert [owner for owner, mapped in owners.items() if mapped] == [stray.id]
        (song,) = songs.values()
        assert song.artists[0].artist_id == stray.id


class TestWhatDecides:
    async def test_the_artists_whose_group_can_change(self, library: Library):
        """In a group, named by an answer, or on a page that another one shares."""
        lead, member, said, asked, page, same_page, own_page, plain = [
            await library.artist(f"Artist {n}") for n in range(8)
        ]
        await library.song("One", 1, page)
        await library.song("Both", 1, page, page)
        await library.join(member, lead)
        await library.groups.save_answers(
            [ArtistAnswer(pair_of(said.id, asked.id), False, _SAID)],
            user_id=TEST_USER_ID,
        )
        await library.artists.set_page_mbids(
            {page.id: "mb-1", same_page.id: "mb-1", own_page.id: "mb-2"},
            user_id=TEST_USER_ID,
        )

        found = await library.groups.list_joinable(user_id=TEST_USER_ID)

        assert {a.id: a for a in found} == {
            a.id: a
            for a in (
                JoinableArtist(lead.id, None, 0),
                JoinableArtist(member.id, None, 0, lead.id),
                JoinableArtist(said.id, None, 0),
                JoinableArtist(asked.id, None, 0),
                JoinableArtist(page.id, "mb-1", 2),
                JoinableArtist(same_page.id, "mb-1", 0),
            )
        }
        with_plain = await library.groups.list_joinable(
            user_id=TEST_USER_ID, also=[plain.id, lead.id, uuid7()]
        )
        assert {a.id for a in with_plain} == {a.id for a in found} | {plain.id}

    async def test_a_song_that_credits_two_of_them(self, joined: Joined):
        ids = [joined.justice.id, joined.stray.id, joined.jungle.id]
        find = joined.library.groups.find_credited_together

        assert await find(ids, user_id=TEST_USER_ID) == {
            pair_of(joined.justice.id, joined.stray.id),
            pair_of(joined.justice.id, joined.jungle.id),
        }
        assert await find(ids[1:], user_id=TEST_USER_ID) == set()

    async def test_a_later_answer_takes_the_place_of_an_earlier_one(
        self, joined: Joined
    ):
        groups = joined.library.groups
        two, others = (
            pair_of(joined.justice.id, joined.stray.id),
            pair_of(joined.jungle.id, joined.stray.id),
        )
        later = ArtistAnswer(two, False, _SAID + timedelta(days=1))
        await groups.save_answers(
            [ArtistAnswer(two, True, _SAID), ArtistAnswer(others, False, _SAID)],
            user_id=TEST_USER_ID,
        )
        await groups.save_answers([later], user_id=TEST_USER_ID)

        assert await groups.get_answers([joined.justice.id], user_id=TEST_USER_ID) == [
            later
        ]

        await groups.forget_answers([two], user_id=TEST_USER_ID)

        left = await groups.get_answers(list(two), user_id=TEST_USER_ID)
        assert [answer.pair for answer in left] == [others]

    async def test_a_group_has_the_page_of_each_of_its_artists(self, joined: Joined):
        library = joined.library
        await library.artists.set_page_mbids(
            {joined.stray.id: "mb-1"}, user_id=TEST_USER_ID
        )

        found = await library.groups.get_groups(
            [joined.stray.id, joined.jungle.id, uuid7()], user_id=TEST_USER_ID
        )

        assert found.keys() == {joined.stray.id, joined.jungle.id}
        group = found[joined.stray.id]
        assert group.lead_id == joined.justice.id
        assert group.pages == {joined.justice.id: None, joined.stray.id: "mb-1"}

    async def test_a_deleted_lead_leaves_its_members_by_themselves(
        self, joined: Joined, db_session
    ):
        artists = joined.library.artists

        await artists.discard([joined.justice.id], user_id=TEST_USER_ID)

        db_session.expire_all()
        shown = await artists.get_artist_by_id(joined.stray.id, user_id=TEST_USER_ID)
        assert shown is not None
        assert shown.id == joined.stray.id


@pytest.mark.owner_role(PREDICATE)
async def test_another_users_groups_and_answers_do_nothing(db_session):
    """The same acts for two users, who said opposite things about them."""
    mine, theirs = (Library(db_session, f"user-{uuid7()}") for _ in range(2))
    my_artist, their_artist, their_member = (
        await mine.artist("Mono"),
        await theirs.artist("Mono"),
        await theirs.artist("Mono"),
    )
    pair = pair_of(their_artist.id, their_member.id)
    await theirs.groups.save_answers(
        [ArtistAnswer(pair, True, _SAID)], user_id=theirs.user_id
    )
    await theirs.join(their_member, their_artist)
    await theirs.artists.set_page_mbids(
        {their_artist.id: "mb-1"}, user_id=theirs.user_id
    )
    everyone = [my_artist.id, their_artist.id, their_member.id]

    # The intruder writes to rows that it can name, and reads what it can.
    await mine.groups.save_answers(
        [ArtistAnswer(pair, False, _SAID)], user_id=mine.user_id
    )
    await mine.groups.forget_answers([pair], user_id=mine.user_id)
    await mine.groups.set_leads({their_member.id: None}, user_id=mine.user_id)
    await mine.artists.set_page_mbids({their_artist.id: "mb-2"}, user_id=mine.user_id)
    await mine.favorites.unfavorite(their_artist.id, user_id=mine.user_id)

    assert await mine.groups.get_answers(everyone, user_id=mine.user_id) == []
    assert await mine.groups.list_joinable(user_id=mine.user_id) == []
    assert (await mine.groups.get_groups(everyone, user_id=mine.user_id)).keys() == {
        my_artist.id
    }
    assert (await mine.artists.get_profiles(everyone, user_id=mine.user_id)).keys() == {
        my_artist.id
    }
    assert await mine.artists.find_namesakes(user_id=mine.user_id) == {}
    (answer,) = await theirs.groups.get_answers(everyone, user_id=theirs.user_id)
    assert answer.same is True
    groups = await theirs.groups.get_groups([their_member.id], user_id=theirs.user_id)
    assert groups[their_member.id].lead_id == their_artist.id
    assert groups[their_member.id].pages[their_artist.id] == "mb-1"


@pytest.mark.slow
async def test_two_answers_at_one_time_both_count(postgres_url, empty_database):
    """B is A, says one tab. C is B, says another, before the first one commits."""
    del empty_database

    async def _say(session: AsyncSession, one: UUID, other: UUID) -> None:
        uow = get_unit_of_work(session)
        groups = uow.get_artist_group_repository()
        await groups.lock(user_id=TEST_USER_ID)
        await groups.save_answers(
            [ArtistAnswer(pair_of(one, other), True, datetime.now(UTC))],
            user_id=TEST_USER_ID,
        )
        await regroup(uow, user_id=TEST_USER_ID)

    async with racing_sessions(postgres_url, user_id=TEST_USER_ID) as sessions:
        async with sessions() as session:
            a, b, c = [(await Library(session).artist("Mono")).id for _ in range(3)]
            await session.commit()

        async with sessions() as first, sessions() as second:
            await _say(first, a, b)
            second_pid = await second.scalar(select(func.pg_backend_pid()))
            async with asyncio.TaskGroup() as tg:
                _ = tg.create_task(_say(second, b, c))
                await wait_until_blocked(first, second_pid)
                await first.commit()
            await second.commit()

        async with sessions() as session:
            leads = await session.execute(select(DBArtist.id, DBArtist.lead_id))

    assert {row.id: row.lead_id for row in leads} == {a: None, b: a, c: a}
