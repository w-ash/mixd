"""Integration tests for TrackLikeRepository.

Likes are presence rows: liking upserts a ``(user, track, service)`` row and
unliking deletes it. Covers the like/unlike round-trip, the grouped counts
(one GROUP BY, every requested service present, scoped to the owning user),
and which likes an export sends and takes back.
"""

from datetime import UTC, datetime
from uuid import uuid7

from attrs import evolve
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities.preference import PreferenceState
from src.domain.entities.sourced_metadata import MetadataSource
from src.domain.entities.track import ArtistCredit, Track
from src.domain.matching.content_digest import DigestSide
from src.domain.repositories.connector import ConnectorMappingSpec
from src.domain.repositories.resolution import RejectionCandidate
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import make_track_preference
from tests.fixtures.tenants import PREDICATE, TEST_USER_ID

RATED = datetime(2019, 5, 1, 12, tzinfo=UTC)


def _new_track(user_id: str) -> Track:
    """Track with id=None for DB insertion (repo assigns the ID)."""
    return Track(
        id=None,
        user_id=user_id,
        title=f"Track_{uuid7()}",
        artists=[ArtistCredit(credited_name="Test Artist")],
    )


class TestLikeUnlikeRoundTrip:
    """A like is a row; an unlike removes it."""

    async def test_like_then_unlike_is_insert_then_delete(self, db_session):
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()
        like_repo = uow.get_like_repository()

        user_id = TEST_USER_ID
        track = await track_repo.save_track(_new_track(user_id))

        before = datetime.now(UTC)
        saved = await like_repo.save_track_likes_batch(
            [(track.id, "spotify", None)], user_id=user_id
        )
        assert [like.service for like in saved] == ["spotify"]
        # No liked_at given: the like is stamped with the time it was saved.
        assert saved[0].liked_at is not None
        assert before <= saved[0].liked_at <= datetime.now(UTC)
        stored = await like_repo.get_likes([track.id], ["spotify"], user_id=user_id)
        assert [(like.track_id, like.service) for like in stored] == [
            (track.id, "spotify")
        ]

        deleted = await like_repo.delete_track_likes_batch(
            [(track.id, "spotify")], user_id=user_id
        )
        assert deleted == 1
        assert await like_repo.get_likes([track.id], ["spotify"], user_id=user_id) == []

    async def test_relike_is_an_upsert_on_the_same_row(self, db_session):
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()
        like_repo = uow.get_like_repository()

        user_id = TEST_USER_ID
        track = await track_repo.save_track(_new_track(user_id))
        liked_at = datetime(2024, 1, 1, tzinfo=UTC)

        await like_repo.save_track_likes_batch(
            [(track.id, "spotify", None)], user_id=user_id
        )
        await like_repo.save_track_likes_batch(
            [(track.id, "spotify", liked_at)], user_id=user_id
        )

        likes = await like_repo.get_likes([track.id], ["spotify"], user_id=user_id)
        assert len(likes) == 1
        assert likes[0].liked_at == liked_at

    @pytest.mark.owner_role(PREDICATE)
    async def test_delete_ignores_missing_rows_and_other_users(self, db_session):
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()
        like_repo = uow.get_like_repository()

        owner = f"rt-owner-{uuid7()}"
        track = await track_repo.save_track(_new_track(owner))
        await like_repo.save_track_likes_batch(
            [(track.id, "spotify", None)], user_id=owner
        )

        assert (
            await like_repo.delete_track_likes_batch(
                [(track.id, "spotify")], user_id=f"rt-other-{uuid7()}"
            )
            == 0
        )
        assert (
            await like_repo.delete_track_likes_batch(
                [(track.id, "lastfm")], user_id=owner
            )
            == 0
        )
        assert await like_repo.delete_track_likes_batch([], user_id=owner) == 0
        assert (
            len(await like_repo.get_likes([track.id], ["spotify"], user_id=owner)) == 1
        )


async def test_a_like_that_mixd_took_back_is_no_like_for_any_reader(
    db_session: AsyncSession,
):
    uow = get_unit_of_work(db_session)
    likes, tracks = uow.get_like_repository(), uow.get_track_repository()
    song = await tracks.save_track(_new_track(TEST_USER_ID))
    like = (song.id, "lastfm")
    await likes.save_track_likes_batch([(*like, RATED)], user_id=TEST_USER_ID)
    await likes.ask_removals([(*like, RATED)], user_id=TEST_USER_ID)

    await likes.mark_taken_back([like], user_id=TEST_USER_ID)
    # A change of mind finds nothing to keep, and a second No nothing to take back.
    await likes.cancel_removals([like], user_id=TEST_USER_ID)
    await likes.ask_removals([(*like, datetime.now(UTC))], user_id=TEST_USER_ID)

    who = {"user_id": TEST_USER_ID}
    assert await likes.get_likes([song.id], ["lastfm"], **who) == []
    assert await likes.count_liked_tracks_by_service(["lastfm"], **who) == {"lastfm": 0}
    assert (
        await likes.get_likes_to_take_back("lastfm", ("star",), by_id=False, **who)
        == []
    )
    assert await likes.count_likes_to_take_back(
        {"lastfm": ("star",)}, by_id=(), **who
    ) == {"lastfm": 0}
    db_session.expunge_all()
    stored = (await tracks.find_tracks_by_ids([song.id]))[song.id]
    assert not stored.is_liked_on("lastfm")
    assert (await tracks.list_tracks(library="in", **who))["total"] == 0
    assert (await likes.get_records([song.id], "lastfm", **who))[
        song.id
    ].removal_asked_at == RATED

    await _rate(uow, "star", song, user_id=TEST_USER_ID)
    assert await likes.get_unsynced_likes("lastfm", ("star",), **who) == {
        song.id: RATED
    }


@pytest.mark.parametrize(
    ("source", "goes"), [("manual", True), ("playlist_assignment", False)]
)
async def test_only_a_rating_by_hand_takes_a_like_back(
    db_session: AsyncSession, source: MetadataSource, goes: bool
):
    uow = get_unit_of_work(db_session)
    likes = uow.get_like_repository()
    song = await uow.get_track_repository().save_track(_new_track(TEST_USER_ID))
    await likes.save_track_likes_batch(
        [(song.id, "lastfm", RATED)], user_id=TEST_USER_ID
    )
    await likes.ask_removals([(song.id, "lastfm", RATED)], user_id=TEST_USER_ID)
    rating = make_track_preference(track_id=song.id, state="hmm", source=source)
    await uow.get_preference_repository().set_preferences(
        [rating], user_id=TEST_USER_ID
    )

    marked = await likes.get_likes_to_take_back(
        "lastfm", ("star", "yah"), by_id=False, user_id=TEST_USER_ID
    )

    assert marked == ([song.id] if goes else [])


async def _rate(uow, state: PreferenceState, *tracks: Track, user_id: str) -> None:
    await uow.get_preference_repository().set_preferences(
        [
            make_track_preference(
                track_id=track.id, state=state, preferred_at=RATED, user_id=user_id
            )
            for track in tracks
        ],
        user_id=user_id,
    )


class TestLikesToSend:
    """The songs rated high enough that a service has no like for."""

    async def test_only_a_rating_that_counts_there_is_sent(self, db_session):
        uow = get_unit_of_work(db_session)
        states: tuple[PreferenceState, ...] = ("star", "yah", "hmm", "skip", "nah")
        songs = await uow.get_track_repository().save_tracks([
            _new_track(TEST_USER_ID) for _ in states
        ])
        rated = dict(zip(states, songs, strict=True))
        for state, song in rated.items():
            await _rate(uow, state, song, user_id=TEST_USER_ID)
        likes = uow.get_like_repository()

        yah_up = await likes.get_unsynced_likes(
            "lastfm", ("star", "yah"), user_id=TEST_USER_ID
        )
        star_only = await likes.get_unsynced_likes(
            "lastfm", ("star",), user_id=TEST_USER_ID
        )

        assert yah_up == {rated["star"].id: RATED, rated["yah"].id: RATED}
        assert star_only == {rated["star"].id: RATED}

    async def test_the_count_says_what_each_service_lacks(self, db_session):
        uow = get_unit_of_work(db_session)
        like_repo = uow.get_like_repository()
        on_lastfm, star, yah = await uow.get_track_repository().save_tracks([
            _new_track(TEST_USER_ID) for _ in range(3)
        ])
        await _rate(uow, "star", on_lastfm, star, user_id=TEST_USER_ID)
        await _rate(uow, "yah", yah, user_id=TEST_USER_ID)
        await like_repo.save_track_likes_batch(
            [(on_lastfm.id, "lastfm", None)], user_id=TEST_USER_ID
        )

        counts = await like_repo.count_likes_to_send(
            {"lastfm": ("star",), "apple": ("star", "yah")},
            by_id={"apple"},
            needs_isrc=set(),
            user_id=TEST_USER_ID,
        )

        assert counts == {"lastfm": 1, "apple": 3}

    async def test_the_count_leaves_out_what_a_service_cannot_take(self, db_session):
        uow = get_unit_of_work(db_session)
        tracks, likes = uow.get_track_repository(), uow.get_like_repository()
        named, nameless, found_since, refused = await tracks.save_tracks([
            evolve(_new_track(TEST_USER_ID), isrc="GBAYE9200070"),
            evolve(
                _new_track(TEST_USER_ID),
                artists=[ArtistCredit(credited_name="Unknown")],
            ),
            _new_track(TEST_USER_ID),
            evolve(_new_track(TEST_USER_ID), isrc="GBAYE9200071"),
        ])
        await _rate(
            uow, "star", named, nameless, found_since, refused, user_id=TEST_USER_ID
        )
        for service in ("apple", "lastfm"):
            await uow.get_resolution_recorder().remember_not_on_service(
                [named, found_since], user_id=TEST_USER_ID, connector_name=service
            )
            # One recording that it isn't. The service can have the right one.
            await uow.get_resolution_recorder().remember_rejections(
                [
                    RejectionCandidate(
                        connector=DigestSide(identifier="other", title="Other"),
                        candidate_track=refused,
                    )
                ],
                user_id=TEST_USER_ID,
                connector_name=service,
            )
        # A play brought the id, so the export never asked again.
        await uow.get_connector_repository().map_tracks_to_connectors([
            ConnectorMappingSpec(
                track=found_since,
                connector="apple",
                connector_id="1613600188",
                match_method="isrc",
                confidence=100,
            )
        ])

        counts = await likes.count_likes_to_send(
            dict.fromkeys(["apple", "lastfm", "tidal", "spotify"], ("star",)),
            by_id={"apple", "tidal", "spotify"},
            needs_isrc={"apple", "tidal"},
            user_id=TEST_USER_ID,
        )

        # Apple has no id for the first song, and can't be asked about the second.
        # Last.fm finds a song by its names, so what a lookup didn't find there doesn't
        # count, but a song without an artist does. Nobody asked Tidal and Spotify
        # yet, and only Tidal needs an ISRC for that.
        assert counts == {"apple": 2, "lastfm": 3, "tidal": 2, "spotify": 4}

    @pytest.mark.owner_role(PREDICATE)
    async def test_another_users_rows_do_not_count(self, db_session):
        uow = get_unit_of_work(db_session)
        like_repo = uow.get_like_repository()
        owner, other = f"unsync-owner-{uuid7()}", f"unsync-other-{uuid7()}"
        track = await uow.get_track_repository().save_track(_new_track(owner))
        await _rate(uow, "star", track, user_id=owner)
        await like_repo.save_track_likes_batch(
            [(track.id, "lastfm", None)], user_id=other
        )

        assert await like_repo.get_unsynced_likes(
            "lastfm", ("star",), user_id=owner
        ) == {track.id: RATED}
        assert (
            await like_repo.get_unsynced_likes("lastfm", ("star",), user_id=other) == {}
        )


class TestLikesToTakeBack:
    async def test_the_count_and_the_list_leave_out_what_has_no_name_there(
        self, db_session
    ):
        """A like that can't be taken back would be counted for ever."""
        uow = get_unit_of_work(db_session)
        likes = uow.get_like_repository()
        named, nameless = await uow.get_track_repository().save_tracks([
            _new_track(TEST_USER_ID),
            evolve(
                _new_track(TEST_USER_ID),
                artists=[ArtistCredit(credited_name="Unknown")],
            ),
        ])
        for service in ("apple", "lastfm"):
            pairs = [(song.id, service, RATED) for song in (named, nameless)]
            await likes.save_track_likes_batch(pairs, user_id=TEST_USER_ID)
            await likes.ask_removals(pairs, user_id=TEST_USER_ID)
        await uow.get_connector_repository().map_tracks_to_connectors([
            ConnectorMappingSpec(
                track=nameless,
                connector="apple",
                connector_id="1613600188",
                match_method="isrc",
                confidence=100,
            )
        ])

        listed = {
            service: await likes.get_likes_to_take_back(
                service, ("star",), by_id=service == "apple", user_id=TEST_USER_ID
            )
            for service in ("apple", "lastfm")
        }
        counts = await likes.count_likes_to_take_back(
            dict.fromkeys(listed, ("star",)), by_id={"apple"}, user_id=TEST_USER_ID
        )

        assert listed == {"apple": [nameless.id], "lastfm": [named.id]}
        assert counts == {"apple": 1, "lastfm": 1}


class TestCountLikedTracksByService:
    """Grouped like counts across several services in one query."""

    async def test_counts_per_service(self, db_session):
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()
        like_repo = uow.get_like_repository()

        user_id = TEST_USER_ID
        first = await track_repo.save_track(_new_track(user_id))
        second = await track_repo.save_track(_new_track(user_id))

        await like_repo.save_track_likes_batch(
            [
                (first.id, "spotify", None),
                (second.id, "spotify", None),
                (first.id, "lastfm", None),
            ],
            user_id=user_id,
        )

        counts = await like_repo.count_liked_tracks_by_service(
            ["spotify", "lastfm"], user_id=user_id
        )

        assert counts == {"spotify": 2, "lastfm": 1}

    async def test_service_without_likes_maps_to_zero(self, db_session):
        """A service absent from the GROUP BY is still a key, valued 0."""
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()
        like_repo = uow.get_like_repository()

        user_id = TEST_USER_ID
        track = await track_repo.save_track(_new_track(user_id))
        await like_repo.save_track_likes_batch(
            [(track.id, "spotify", None)], user_id=user_id
        )

        counts = await like_repo.count_liked_tracks_by_service(
            ["spotify", "tidal"], user_id=user_id
        )

        assert counts == {"spotify": 1, "tidal": 0}

    async def test_deleted_like_is_absent_from_counts(self, db_session):
        """An unliked track has no row, so it does not count."""
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()
        like_repo = uow.get_like_repository()

        user_id = TEST_USER_ID
        track = await track_repo.save_track(_new_track(user_id))
        await like_repo.save_track_likes_batch(
            [(track.id, "spotify", None)], user_id=user_id
        )
        await like_repo.delete_track_likes_batch(
            [(track.id, "spotify")], user_id=user_id
        )

        assert await like_repo.count_liked_tracks_by_service(
            ["spotify"], user_id=user_id
        ) == {"spotify": 0}

    @pytest.mark.owner_role(PREDICATE)
    async def test_scoped_to_user(self, db_session):
        uow = get_unit_of_work(db_session)
        track_repo = uow.get_track_repository()
        like_repo = uow.get_like_repository()

        owner = f"count-owner-{uuid7()}"
        track = await track_repo.save_track(_new_track(owner))
        await like_repo.save_track_likes_batch(
            [(track.id, "spotify", None)], user_id=owner
        )

        counts = await like_repo.count_liked_tracks_by_service(
            ["spotify"], user_id=f"count-other-{uuid7()}"
        )

        assert counts == {"spotify": 0}

    async def test_empty_services_short_circuits(self, db_session):
        uow = get_unit_of_work(db_session)
        like_repo = uow.get_like_repository()

        assert (
            await like_repo.count_liked_tracks_by_service([], user_id=TEST_USER_ID)
            == {}
        )
